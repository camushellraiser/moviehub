"""Detect collapsed/corrupted native subtitles, without assuming all translations are 1:1."""
from bisect import bisect_left
from dataclasses import dataclass
import math
import re

TIME=re.compile(r'^(\d{2,}:\d{2}:\d{2}[,.]\d{3})\s+-->\s+(\d{2,}:\d{2}:\d{2}[,.]\d{3})(?:\s.*)?$')
WORD=re.compile(r"[^\W\d_]+(?:['’][^\W\d_]+)?",re.UNICODE)
def ms(t):
    h,m,s=t.replace(',','.').split(':')
    return int(h)*3600000+int(m)*60000+round(float(s)*1000)

def word_count(t):
    return len(WORD.findall(re.sub(r'<[^>]*>|\{[^}]*\}','',t)))

def is_dialogue(t):
    # Closed captions and song markers are not proof that a translation omitted speech.
    cleaned=re.sub(r'<[^>]*>|\[[^\]]*\]|\([^)]*\)','',t).strip()
    return bool(cleaned and '♪' not in cleaned and WORD.search(cleaned))

def timed(blocks):
    rows=[]
    for n,t,body in blocks:
        match=TIME.fullmatch(t.strip())
        if not match: raise ValueError('Formato de tiempos SRT no reconocido')
        a,b=map(ms,match.groups())
        if b<=a or (rows and a<rows[-1][0]): raise ValueError('Tiempos SRT no válidos')
        rows.append((a,b,body))
    return rows

@dataclass(frozen=True)
class Integrity:
    status: str
    detail: str
    spanish: int
    english: int=0
    merged: int=0
    severe: int=0
    matched: int=0

def inspect(spanish,english=None):
    es=timed(spanish)
    if not es: raise ValueError('SRT en español vacío')
    n=len(es)
    # Long short phrases alone warrant review, not automatic deletion or retiming.
    long_short=sum(b-a>=12000 and 0<word_count(t)<=7 and is_dialogue(t) for a,b,t in es)
    suspect=long_short>=max(3,math.ceil(n*.008))
    if english is None:
        status='suspect' if suspect else 'no_reference'
        return Integrity(status,f'V3 · {n} bloques ES; {long_short} frases cortas de 12 s o más; sin referencia inglesa',n,severe=long_short)
    en=timed(english)
    if not en: raise ValueError('Respaldo inglés vacío')
    m=len(en); starts=[a for a,_,_ in en]
    matched=merged=severe=0;anchors=[];regions=set()
    tolerance=120  # same SRT timestamps with small rounding differences
    for a,b,t in es:
        start=bisect_left(starts,a-tolerance)
        # Pick a group only if both outer boundaries match the same English timeline.
        choices=[]
        for i in range(start,min(start+8,m)):
            if en[i][0]>a+tolerance:break
            if abs(en[i][0]-a)>tolerance:continue
            for j in range(i,min(i+40,m)):
                if en[j][1]>b+tolerance:break
                if abs(en[j][1]-b)<=tolerance:
                    choices.append((abs(en[i][0]-a)+abs(en[j][1]-b),i,j))
        if not choices:continue
        _,i,j=min(choices)
        matched+=1;anchors.append(a)
        count=j-i+1
        if count<2:continue
        # Joined timelines must be nearly contiguous: otherwise merging can be normal.
        if any(en[k+1][0]-en[k][1]>350 for k in range(i,j)):continue
        speech=[x[2] for x in en[i:j+1] if is_dialogue(x[2])]
        if len(speech)<2 or not is_dialogue(t):continue
        merged+=1
        words=sum(word_count(x) for x in speech)
        sw=word_count(t)
        # Strong pattern: several full English turns collapsed to a short Spanish fragment.
        if words>=8 and sw<=max(3,words*.42) and (len(speech)>=3 or b-a>=6500):
            severe+=1
            regions.add(a//max(1,(es[-1][1]-es[0][0])//8))
    detail=f'V3 · {n} ES/{m} EN; {matched} coincidencias de tiempos; {merged} fusiones; {severe} fusiones con pérdida probable'
    span=es[-1][1]-es[0][0]
    same_timeline=matched>=max(10,math.ceil(n*.65)) and anchors and anchors[-1]-anchors[0]>=span*.60
    # Different SDH/non-SDH files can have very different counts. Require many
    # contiguous merged groups, matching boundaries and repeated text compression.
    corrupt=bool(same_timeline and n<m*.80 and merged>=max(8,math.ceil(n*.10)) and severe>=max(5,math.ceil(n*.025)) and len(regions)>=3)
    if corrupt:return Integrity('corrupt',detail,n,m,merged,severe,matched)
    if suspect:return Integrity('suspect',detail+f'; {long_short} duraciones atípicas',n,m,merged,severe,matched)
    if not same_timeline:return Integrity('different',detail+'; referencias no comparables con certeza',n,m,merged,severe,matched)
    return Integrity('compatible',detail,n,m,merged,severe,matched)
