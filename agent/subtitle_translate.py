"""MovieHub local SRT translator. Non-destructive validation stage."""
import argparse
import json
import re
from pathlib import Path
from subtitle_quality import (QualityError, reasons, known_annotation, known_equivalent_sequence,
    known_conversational_dialogue, split_sentences, speaker_turns, SPEAKER_MARKER, validate_pairs)
from subtitle_fallback import candidates as fallback_candidates

TIMING = re.compile(r'^\d{2}:\d{2}:\d{2},\d{3} --> \d{2}:\d{2}:\d{2},\d{3}.*$')
def parse(text):
    blocks=[]
    for block in re.split(r'\n[ \t]*\n', text.strip()):
        lines=block.splitlines()
        if len(lines)<3 or not lines[0].isdigit() or not TIMING.fullmatch(lines[1]):
            raise ValueError('Invalid SRT block')
        blocks.append((lines[0],lines[1],'\n'.join(lines[2:])))
    return blocks

# Exact, reviewed translations for short cues that neural models often expand
# or hallucinate. Punctuation is part of the key: questions are never silently
# converted to statements. No fuzzy matching or arbitrary proper-name copying.
COMMON_CUES = {
    "mm-hm.": "Ajá.", "mm-hm": "Ajá.", "mm-hmm.": "Ajá.",
    "mhm.": "Ajá.", "uh-huh.": "Ajá.", "uh-huh": "Ajá.",
    "whoa!": "¡Vaya!", "whoa.": "Vaya.", "oh.": "Ah.", "oh!": "¡Ah!",
    "oh?": "¿Ah, sí?", "ah.": "Ah.", "ah!": "¡Ah!",
    "hello.": "Hola.", "hello!": "¡Hola!", "hello": "Hola", "hello?": "¿Hola?",
    "hi.": "Hola.", "hi!": "¡Hola!", "hi": "Hola",
    "hey.": "Oye.", "hey!": "¡Oye!", "hey": "Oye",
    "yes.": "Sí.", "yes!": "¡Sí!", "yes?": "¿Sí?", "yes": "Sí",
    "yeah.": "Sí.", "yeah!": "¡Sí!", "yeah": "Sí",
    "no.": "No.", "no!": "¡No!", "no?": "¿No?", "no": "No",
    "okay.": "Está bien.", "okay!": "¡Está bien!", "okay?": "¿De acuerdo?",
    "okay": "Está bien", "ok.": "Está bien.", "ok": "Está bien",
    "all right.": "De acuerdo.", "all right": "De acuerdo",
    "okay. all right.": "De acuerdo. Está bien.",
    "okay. okay.": "Bien. Está bien.",
    "okay. it's okay. okay.": "Bien. No pasa nada. Está bien.",
    "it's okay.": "Está bien.", "it's all right.": "No pasa nada.",
    "thanks.": "Gracias.", "thanks!": "¡Gracias!", "thanks": "Gracias",
    "thank you.": "Gracias.", "thank you!": "¡Gracias!", "thank you": "Gracias",
    "thank you very much.": "Muchas gracias.",
    "you're welcome.": "De nada.", "sorry.": "Lo siento.", "sorry!": "¡Perdón!",
    "i'm sorry.": "Lo siento.", "excuse me.": "Disculpa.",
    "good morning.": "Buenos días.", "good night.": "Buenas noches.",
    "good evening.": "Buenas noches.", "goodbye.": "Adiós.", "bye.": "Adiós.",
    "see you.": "Nos vemos.", "please.": "Por favor.", "please!": "¡Por favor!",
    "what happened?": "¿Qué pasó?", "what are you talking about?": "¿De qué hablas?",
    "what?": "¿Qué?", "why?": "¿Por qué?", "where?": "¿Dónde?",
    "who?": "¿Quién?", "when?": "¿Cuándo?", "how?": "¿Cómo?",
    "i don't know.": "No sé.", "i don't know": "No sé",
    "i know.": "Lo sé.", "i see.": "Ya veo.",
    "help!": "¡Ayuda!", "help me!": "¡Ayúdame!",
    "wait!": "¡Espera!", "wait.": "Espera.", "stop!": "¡Alto!",
    "come on!": "¡Vamos!", "come on.": "Vamos.",
    "come on! come on!": "¡Vamos! ¡Vamos!",
    "get in, get in.": "Entra, entra.",
    "hoho!": "¡Jojo!",
    "yeah.\n- okay. all right.": "Sí.\n- De acuerdo. Está bien.",
    "- hey. hey.\n- whoa. whoa. hey. come on.": "- Oye, oye.\n- Ey, ey. Oye, vamos.",
}
# Only unambiguous case-sensitive standalone names, with original punctuation.
# Do NOT infer a name merely from an initial capital in a subtitle.
COMMON_NAMES = frozenset("Ryan Emma Ricky Michael Elizabeth William Robert David James John Sarah Jessica Daniel Emily Olivia Sophia Alice Henry Matthew Christopher Andrew Jennifer Rebecca Nicholas Benjamin Samuel Abigail".split())

def known_cue(source):
    key = '\n'.join(' '.join(line.split()) for line in source.strip().splitlines())
    key = key.replace("’", "'")
    result=COMMON_CUES.get(key.casefold())
    if result is not None:
        return result
    m=re.fullmatch(r'(- )?([A-Z][a-z]+)([.!?…]*?)',key)
    if m and m.group(2) in COMMON_NAMES:
        prefix,name,punctuation=m.groups()
        prefix=prefix or ''
        if punctuation=='?':
            return prefix+'¿'+name+'?'
        if punctuation=='!':
            return prefix+'¡'+name+'!'
        return prefix+name+punctuation
    # Preserve speaker marker when the rest of an exact short phrase is known.
    if key.startswith('- '):
        match=COMMON_CUES.get(key[2:].casefold())
        if match is not None: return '- '+match
    return None

def deterministic_cue(source):
    for candidate in (known_annotation(source), known_equivalent_sequence(source), known_cue(source), known_conversational_dialogue(source)):
        if candidate is not None and not reasons(source,candidate):
            return candidate
    return None


class PrimaryUnavailable(RuntimeError):
    def __init__(self,original):
        self.original=original
        super().__init__('Primary translator unavailable')

_engine=None
def _translate_once(batch, retry=False):
    global _engine
    import keyring, requests
    token=keyring.get_password('MovieHub Agent AL','translator_token')
    if token:
        try:
            with requests.Session() as session:
                session.trust_env=False
                r=session.post('http://192.168.1.107:8765/translate',headers={'Authorization':'Bearer '+token},json={'lines':batch,'retry':retry},timeout=60)
                r.raise_for_status()
                result=r.json()['translations']
                if not isinstance(result,list) or len(result)!=len(batch) or any(not isinstance(x,str) or not x.strip() or re.search(r'\n\s*\n',x) for x in result): raise ValueError('Invalid remote translation')
                return result
        except (requests.ConnectionError,requests.Timeout,requests.HTTPError) as exc:
            raise PrimaryUnavailable(exc) from exc
    import torch
    from transformers import AutoTokenizer, AutoModelForSeq2SeqLM
    if _engine is None:
        torch.set_num_threads(6)
        name='facebook/nllb-200-distilled-600M'
        tokenizer=AutoTokenizer.from_pretrained(name,src_lang='eng_Latn')
        model=AutoModelForSeq2SeqLM.from_pretrained(name).eval()
        _engine=(tokenizer,model)
    tokenizer,model=_engine
    inputs=tokenizer(batch,return_tensors='pt',padding=True)
    if inputs.input_ids.shape[1]>512: raise ValueError('Subtitle exceeds model input limit')
    with torch.inference_mode():
        tokens=model.generate(**inputs,forced_bos_token_id=tokenizer.convert_tokens_to_ids('spa_Latn'),max_new_tokens=256,num_beams=5 if retry else 3)
    result=tokenizer.batch_decode(tokens,skip_special_tokens=True)
    if len(result)!=len(batch) or any(not x.strip() or re.search(r'\n\s*\n',x) for x in result): raise ValueError('Invalid translation')
    return result

def _recover_segments(source,primary=True):
    """Reconstruct explicit turns and sentences via both engines.

    All independently translated parts must pass QA; the combined subtitle
    must also pass QA against the original cue. No timestamps are changed.
    """
    groups=[split_sentences(line) for line in source.splitlines()]
    count=sum(map(len,groups))
    if not 2<=count<=8 or any(not group for group in groups):
        return None
    parts=[]
    marks=[]
    for group in groups:
        for part in group:
            marker=SPEAKER_MARKER.match(part)
            marks.append(bool(marker))
            parts.append(part[marker.end():] if marker else part)
    translated=translate(parts,recover=False,primary=primary)
    rebuilt=[]
    for part,has_marker,candidate in zip(parts,marks,translated):
        if '\n' in candidate or '\r' in candidate:
            return None
        candidate=candidate.strip()
        if has_marker: candidate=SPEAKER_MARKER.sub('',candidate,count=1)
        if reasons(part,candidate): return None
        rebuilt.append(('- ' if has_marker else '')+candidate)
    result=[]
    offset=0
    for group in groups:
        result.append(' '.join(rebuilt[offset:offset+len(group)]))
        offset+=len(group)
    combined='\n'.join(result)
    return combined if not reasons(source,combined) else None

def _recover_variant(source,primary=True):
    """Try conservative punctuation/typography normalization, not paraphrasing.

    The neural engine may behave differently when typographic punctuation
    or a speaker marker is removed. Meaning-bearing words are unchanged.
    """
    if '\n' in source or '\r' in source or len(source)>2000:
        return None
    raw=source.strip()
    marker=SPEAKER_MARKER.match(raw)
    text=raw[marker.end():] if marker else raw
    variant=(text.replace('’',"'").replace('‘',"'")
             .replace('“','"').replace('”','"').replace('…','...'))
    variant=re.sub(r'\s+',' ',variant).strip()
    if variant==source and not marker: return None
    if not variant: return None
    candidate=translate([variant],recover=False,primary=primary)[0]
    if marker: candidate='- '+SPEAKER_MARKER.sub('',candidate.strip(),count=1)
    return candidate if not reasons(source,candidate) else None


class BatchQualityError(QualityError):
    """Only accepted lines are retained; rejected lines are explicitly missing."""
    def __init__(self, results, issues, rejected_candidates=None, transport_error=None):
        self.results=list(results)
        self.issues=dict(issues)
        self.rejected_candidates=dict(rejected_candidates or {})
        self.transport_error=transport_error
        summary='; '.join(str(i+1)+': '+','.join(flags) for i,flags in sorted(issues.items()))
        super().__init__('Translation quality review required: '+summary)

def _translate_speaker_batch(batch,result,primary):
    """Preempt omissions: send explicit speaker turns as independent inputs.

    Batch across several cues to avoid a model startup for every short turn.
    A partial response never replaces or removes a cue; failed cues proceed
    through the ordinary direct and segmented recovery pipeline.
    """
    jobs=[]
    flat=[]
    for index,source in enumerate(batch):
        if result[index] is not None: continue
        turns=speaker_turns(source)
        if not turns or len(turns)>8 or any(not x.strip() for x in turns): continue
        jobs.append((index,len(flat),len(turns)))
        flat.extend(turns)
    if not flat: return None
    translated=[]
    outage=None
    for offset in range(0,len(flat),12):
        chunk=flat[offset:offset+12]
        try:
            candidates=translate(chunk,recover=False,primary=primary and outage is None)
        except BatchQualityError as exc:
            candidates=exc.results
            if exc.transport_error is not None: outage=exc.transport_error
        if len(candidates)!=len(chunk): candidates=[None]*len(chunk)
        translated.extend(candidates)
    for index,offset,count in jobs:
        parts=translated[offset:offset+count]
        if any(not isinstance(t,str) or '\n' in t or '\r' in t for t in parts): continue
        combined='\n'.join('- '+SPEAKER_MARKER.sub('',t.strip(),count=1) for t in parts)
        if not reasons(batch[index],combined): result[index]=combined
    return outage

def translate(batch, *, recover=True, primary=True):
    # Translate a batch first. For suspicious outputs, try individual decoding
    # in both modes. A failed cue never prevents the remaining cues being checked.
    result=[deterministic_cue(line) for line in batch]
    outage=_translate_speaker_batch(batch,result,primary) if recover else None
    pending=[i for i,v in enumerate(result) if v is None]
    if pending and primary and outage is None:
        try:
            translated=_translate_once([batch[i] for i in pending])
            for i,t in zip(pending,translated): result[i]=t
        except PrimaryUnavailable as exc:
            outage=exc.original
        except ValueError:
            # A malformed output for one batch must not lose every cue.
            pass
    issues={}
    rejected_candidates={}
    for i,(source,target) in enumerate(zip(batch,result)):
        flags=reasons(source,target)
        if not flags:
            continue
        last_candidate=target
        for retry in (() if outage is not None or not primary else (True,False)):
            try:
                replacement=_translate_once([source],retry=retry)[0]
            except PrimaryUnavailable as exc:
                outage=exc.original
                break
            except ValueError:
                flags=['invalid_model_reply']
                continue
            last_candidate=replacement
            flags=reasons(source,replacement)
            if not flags:
                result[i]=replacement
                break
        if flags:
            issues[i]=flags if outage is None else list(dict.fromkeys(flags+['primary_unavailable']))
            if isinstance(last_candidate,str):
                rejected_candidates[i]=last_candidate[:500]
            result[i]=None
    if issues:
        # One independent local inference for the entire rejected subset, not
        # a per-dialogue subprocess. Ranked alternatives still pass source QA.
        indexes=sorted(issues)
        alternate=fallback_candidates([batch[i] for i in indexes])
        if alternate is not None and len(alternate)==len(indexes):
            recovered=0
            for i,choices in zip(indexes,alternate):
                for candidate in choices:
                    if not reasons(batch[i],candidate):
                        result[i]=candidate
                        issues.pop(i,None)
                        rejected_candidates.pop(i,None)
                        recovered+=1
                        break
                else:
                    if choices: rejected_candidates[i]=choices[0][:500]
            print(f'Respaldo Marian: {recovered}/{len(indexes)} dialogos recuperados',flush=True)
    if issues and recover:
        # Once direct candidates from the two models are exhausted, try
        # independent translation of clearly delimited parts and harmless
        # typography variants. This is reusable across all films.
        for i in sorted(issues):
            source=batch[i]
            for method in (_recover_segments,_recover_variant):
                try:
                    candidate=method(source,primary=primary and outage is None)
                except BatchQualityError as exc:
                    if exc.transport_error is not None: outage=exc.transport_error
                    continue
                if candidate is None or reasons(source,candidate): continue
                result[i]=candidate
                issues.pop(i,None)
                rejected_candidates.pop(i,None)
                print(f'Recuperacion por fragmentos: dialogo {i+1}',flush=True)
                break
    if issues:
        raise BatchQualityError(result,issues,rejected_candidates,transport_error=outage)
    return result

def main():
    p=argparse.ArgumentParser()
    p.add_argument('source',type=Path)
    args=p.parse_args()
    source=args.source
    if source.suffix.lower()!='.srt': raise ValueError('Expected SRT')
    original=parse(source.read_text(encoding='utf-8-sig'))
    translated=[]
    for i in range(0,len(original),12):
        batch=original[i:i+12]
        result=translate([b[2] for b in batch])
        translated.extend((b[0],b[1],t) for b,t in zip(batch,result))
        print(f'{len(translated)}/{len(original)}',flush=True)
    output='\n\n'.join('\n'.join(b) for b in translated)+'\n'
    if [b[:2] for b in parse(output)] != [b[:2] for b in original]:
        raise ValueError('Timing validation failed')
    validate_pairs(original,parse(output))
    stem=re.sub(r'[._-](en|eng|english)$','',source.stem,flags=re.I)
    target=source.with_name(stem+'.es-MX.srt')
    with target.open('x',encoding='utf-8') as f: f.write(output)
    print('Validated structure:',target)
    print('Original retained for quality review and torrent integrity.')
if __name__=='__main__': main()
