"""Conservative, source-aware subtitle QA. Heuristics catch anomalies, not meaning."""
from collections import Counter
import re
import unicodedata

class QualityError(ValueError):
    pass

def words(text):
    text=re.sub(r'<[^>]*>', '', text)
    text=''.join(c for c in unicodedata.normalize('NFKD',text.casefold()) if not unicodedata.combining(c))
    return re.findall(r'[^\W_]+',text,re.UNICODE)

def longest_run(tokens,n):
    best=0
    for i in range(len(tokens)-n+1):
        chunk=tokens[i:i+n]
        j=i+n
        while tokens[j:j+n]==chunk:
            j+=n
        best=max(best,(j-i)//n)
    return best

ANNOTATION=re.compile(r'^(?:[\s?♫♪]*\[[^\]]+\][\s?♫♪]*)+$')
GENERIC_QUESTIONS={'que es eso','que es esto','que pasa','que quieres','que quieres decir',
                   'que','que me pasa','que haces'}
QUESTION_WORDS={'what','why','where','how','who','when','which','whom','whose'}
QUESTION_START=QUESTION_WORDS|{'is','are','am','was','were','do','does','did','can','could','will','would','shall','should','have','has','had','may','might','must'}
# A dialogue opener is not part of the interrogative clause. Recognize only
# narrowly defined openers followed by interrogative syntax, not a WH word
# somewhere in a statement (e.g. "So I know what" or "So what I mean").
QUESTION_OPENERS=(
    ('all','right'),('i','mean'),('you','know'),
    ('so',),('well',),('and',),('but',),('oh',),('hey',),
    ('ok',),('okay',),('now',),('then',),('wait',),('look',),('listen',),
)
QUESTION_AUX=QUESTION_START-QUESTION_WORDS
QUESTION_SUBJECTS={'i','you','he','she','it','we','they','there','this','that','these','those'}
WH_SUBJECT_VERBS={'happened','happens','came','comes','went','goes','called','died','won','left','said','knows','cares','matters','changed','broke','fell'}

def implicit_prefixed_question(source):
    """One likely question missing punctuation, after conversational openers.

    This is a constrained syntax check, not a general semantic evaluator.
    Explicit question punctuation and existing direct-question rules remain
    independent; embedded clauses and imperatives do not get an allowance.
    """
    if not isinstance(source,str) or '?' in source or '\n' in source or '\r' in source:
        return False
    original=re.sub(r'<[^>]*>','',source).strip().replace('’',"'")
    raw=original.lower()
    if not raw or raw.endswith(('.', '!', ';')) or ANNOTATION.fullmatch(raw):
        return False
    if re.search(r'[.!?;:]',raw):
        return False
    # A comma-separated name/address can precede an actual question whose
    # closing punctuation appears in the next cue. Only a title-cased
    # one/two-word address and an interrogative clause are allowed.
    # Never treat arbitrary comma-separated statements as questions.
    address=re.fullmatch(r"([A-Z][a-z]+(?:[-'][A-Z]?[a-z]+)?(?: +[A-Z][a-z]+)?) *, *(.+)", original)
    consumed=False
    if address:
        raw=address.group(2).lower()
        consumed=True
    tokens=re.findall(r"[a-z]+(?:'[a-z]+)?",raw)
    for _ in range(3):
        prefix=next((p for p in QUESTION_OPENERS if tokens[:len(p)]==list(p)),None)
        if prefix is None: break
        consumed=True
        tokens=tokens[len(prefix):]
    if not consumed or not tokens: return False
    first=tokens[0]
    if "'" in first:
        stem,ending=first.split("'",1)
        # Exclude common embedded predicate fragments ("what's done is").
        if len(tokens)>=3 and tokens[2] in ('is','was','are','were'): return False
        return stem in QUESTION_WORDS and ending in ('s','re','d','ll','ve') and len(tokens)>1
    if first in QUESTION_WORDS:
        if len(tokens)==1: return True
        second=tokens[1]
        if second in QUESTION_AUX: return True
        if second in WH_SUBJECT_VERBS:
            return not (len(tokens)>=3 and tokens[2] in ('is','was','are','were'))
        if first in ('what','how') and second=='about': return True
        if first=='why' and second=='not': return True
        return False
    if first in QUESTION_AUX and len(tokens)>=2 and tokens[1] in QUESTION_SUBJECTS:
        # "Well, do it" is an imperative, not an interrogative.
        if first in ('do','have') and tokens[1] in ('it','this','that','these','those'):
            return False
        return True
    return False

def normalized(text):
    return ' '.join(re.findall(r'[^\W_]+', ''.join(c for c in unicodedata.normalize('NFKD',text.casefold()) if not unicodedata.combining(c)), re.UNICODE))

# A narrowly scoped equivalence grammar for standalone repeated expressions.
# No arbitrary semantic guessing. "Hi, hello, hi" is three greetings, just
# as "Hola, hola, hola" is three greetings. Mixed meanings are not merged.
SHORT_EQUIVALENTS = (
    (('hi','hello'), ('hola',), 'hola'),
    (('yes','yeah','yep','yup'), ('sí',), 'sí'),
    (('no','nope'), ('no',), 'no'),
    (('thanks','thank you'), ('gracias',), 'gracias'),
    (('bye','goodbye'), ('adiós',), 'adiós'),
    (('ok','okay','alright','all right'), ('está bien','de acuerdo','bien','vale','ok'), 'está bien'),
)

def _equivalent_sequence(text, side):
    if not isinstance(text,str) or len(text)>90 or '\n' in text or '\r' in text:
        return None
    raw=text.strip()
    speaker=''
    if raw.startswith('- '): speaker,raw='- ',raw[2:].strip()
    ending=raw[-1:] if raw[-1:] in ('.','!','?') else ''
    if ending: raw=raw[:-1].strip()
    if side==1 and raw[:1] in ('¡','¿'):
        if (raw[0],ending) not in (('¡','!'),('¿','?')): return None
        raw=raw[1:].strip()
    # Only complete standalone phrases and simple separators. Do not strip
    # bracketed sound labels, names, speaker changes, or arbitrary words.
    if not re.fullmatch(r'[^\W\d_]+(?:[ \t,;]+[^\W\d_]+)*',raw,re.UNICODE):
        return None
    tokens=words(raw)
    for group,(english,spanish,canonical) in enumerate(SHORT_EQUIVALENTS):
        phrases=sorted((words(v) for v in (english if side==0 else spanish)),key=len,reverse=True)
        count=0
        pos=0
        while pos<len(tokens):
            phrase=next((v for v in phrases if tokens[pos:pos+len(v)]==v),None)
            if phrase is None: break
            pos+=len(phrase)
            count+=1
        if pos==len(tokens) and 1<=count<=5:
            return group,count,canonical,speaker,ending
    return None

def known_equivalent_sequence(source):
    seq=_equivalent_sequence(source,0)
    if seq is None or seq[1]<2:
        return None
    group,count,canonical,speaker,ending=seq
    body=', '.join([canonical.capitalize()]+[canonical]*(count-1))
    opening={'!':'¡','?':'¿'}.get(ending,'')
    return speaker+opening+body+ending


# Small, composable grammar for short spoken utterances. Every part must
# be known: never extrapolate a translation of an arbitrary sentence.
DISCOURSE_WORDS = {
    'um':'eh', 'uh':'eh', 'erm':'eh', 'er':'eh', 'hmm':'mmm', 'hm':'mmm',
    'mm':'mmm', 'mhm':'ajá', 'uh-huh':'ajá', 'mm-hm':'ajá', 'mm-hmm':'ajá',
    'huh':'eh', 'oh':'ah', 'ah':'ah', 'wow':'vaya', 'whoa':'vaya',
    'well':'bueno', 'hey':'oye', 'please':'por favor',
    'what':'qué', 'why':'por qué', 'who':'quién', 'where':'dónde',
    'when':'cuándo', 'how':'cómo',
}
INTERRUPTED_QUESTIONS = {
    'wha':'qué','what':'qué','why':'por qué','who':'quién',
    'wher':'dónde','where':'dónde','when':'cuándo','how':'cómo',
}
SPEAKER_MARKER = re.compile(r'^[-–—][ \t]+')

def speaker_turns(text):
    """Explicit speaker changes; ordinary unmarked line wrapping is not a turn."""
    if not isinstance(text,str) or '\n' not in text:
        return None
    lines=[line.strip() for line in text.splitlines()]
    if len(lines)<2 or not lines[0] or not all(SPEAKER_MARKER.match(line) for line in lines[1:]):
        return None
    return [SPEAKER_MARKER.sub('',line,count=1) for line in lines]

def split_sentences(text):
    """Conservative boundaries for independent dialogue recovery."""
    parts=[]
    current=''
    for part in re.split(r'(?<=[.!?…])[ \t]+',text.strip()):
        current=(current+' '+part).strip() if current else part
        # Do not split common titles, initials, or abbreviated words.
        if re.search(r'(?:\b(?:Mr|Mrs|Ms|Dr|Prof|St|Jr|Sr|etc|vs|e\.g|i\.e)\.|\b[A-Z]\.)$',current,re.I):
            continue
        if current: parts.append(current)
        current=''
    if current: parts.append(current)
    return parts

def _known_conversation_sentence(source):
    raw=source.strip()
    if not raw: return None
    # Genuine interruptions such as "Wha--?" aren't made-up questions.
    cut=re.fullmatch(r'([a-z]+)(?:--+|[-–—])\?',raw,re.I)
    if cut and cut[1].casefold() in INTERRUPTED_QUESTIONS:
        body=INTERRUPTED_QUESTIONS[cut[1].casefold()]
        return '¿'+body.capitalize()+'...?'
    ending_match=re.search(r'(?:\.{2,}|…+|[!?]|\.)$',raw)
    ending=ending_match.group() if ending_match else ''
    body=raw[:-len(ending)].strip() if ending else raw
    if ending.startswith('..') or '…' in ending: ending='...'
    if not body: return None
    # A repeated equivalent expression may contain a different number of
    # words in the two languages; preserve the number of utterances.
    sequence=known_equivalent_sequence(raw)
    if sequence is not None: return sequence
    pieces=re.split(r'([,;])',body)
    if len(pieces)>15: return None
    output=[]
    for i,part in enumerate(pieces):
        if i%2:
            output.append(part+' ')
            continue
        token=' '.join(part.casefold().split())
        translated=next((canonical for en,_,canonical in SHORT_EQUIVALENTS if token in en),None)
        if translated is None: translated=DISCOURSE_WORDS.get(token)
        if translated is None: return None
        # A standalone WH word is a question only when the source explicitly is.
        if token in QUESTION_WORDS and ending!='?': return None
        output.append(translated.capitalize() if i==0 else translated)
    opening={'?':'¿','!':'¡'}.get(ending,'')
    return opening+''.join(output)+ending

def known_conversational_dialogue(source):
    """Translate a fully parsed short utterance, punctuation and turns intact.

    Mixed interjections, repetitions, ellipses, and interrupted questions
    are compositional, not movie-specific exceptions. Unknown parts fail
    closed and go through independent neural translation instead.
    """
    if not isinstance(source,str) or not 0<len(source)<=180:
        return None
    lines=source.splitlines()
    if not 1<=len(lines)<=4: return None
    output=[]
    count=0
    for line in lines:
        line=line.strip()
        marker=SPEAKER_MARKER.match(line)
        prefix='- ' if marker else ''
        if marker: line=line[marker.end():]
        parts=split_sentences(line)
        if not parts: return None
        count+=len(parts)
        if count>10: return None
        translated=[_known_conversation_sentence(part) for part in parts]
        if any(x is None for x in translated): return None
        output.append(prefix+' '.join(translated))
    return '\n'.join(output)


# Known sound labels are translated deterministically; other labels still go through QA.
SOUNDS={
    'ethereal music': 'música etérea',
    'tense music': 'música de tensión',
    'arrow swishes, a loud crash': 'una flecha silba y se oye un fuerte estruendo',
    'demon roars': 'el demonio ruge',
    'music intensifies': 'la música se intensifica',
    'sword swishes': 'la espada silba',
    'dramatic music': 'música dramática',
    'trumpet blows': 'suena una trompeta',
    'loud thud': 'golpe fuerte',
    'elephant trumpets aggressively': 'el elefante barrita con fuerza',
    'elephant trumpets': 'el elefante barrita',
    'thunder rumbles': 'retumba el trueno',
    'a loud thud': 'un golpe fuerte',
    'somber music': 'música sombría',
    'demons cry': 'los demonios gritan',
    'musical instrument': 'instrumento musical',
    'knife swishes': 'el cuchillo silba',
    'intense music': 'música intensa',
    'veena note plays': 'suena una nota de vina',
    'demon screams': 'el demonio grita',
    'music builds up': 'la música va en aumento',
    'horse neighs': 'el caballo relincha',
    'waves crash': 'rompen las olas',
    'snake hisses': 'la serpiente sisea',
    'bear growls': 'el oso gruñe',
    'triumphant music': 'música triunfal',
    'crackling': 'crepitar',
    'rumbling': 'retumbo',
    'epic music': 'música épica',
    'wind wooshes': 'silba el viento',
    'soldiers laugh': 'los soldados ríen',
    'wood cracks': 'cruje la madera',
    'music rises': 'la música aumenta',
    'swords swish': 'las espadas silban',
    'bell dongs': 'tañe una campana',
    'glass shatters': 'se rompe el vidrio',
    'stones crumble': 'las piedras se desmoronan',
    'arrows swish': 'las flechas silban',
    'ominous music': 'música amenazante',
    'horses neigh': 'los caballos relinchan',
    'music fades': 'la música se desvanece',
    'stones clatter': 'las piedras chocan',
    'sentimental music': 'música sentimental',
    'majestic music': 'música majestuosa',
    'subjects cheer': 'los súbditos vitorean',
    'ceremonial music': 'música ceremonial',
    'flesh squelches': 'sonido húmedo de carne',
    'bells chime': 'repican las campanas',
    'flames roar': 'rugido de las llamas',
    'people scream': 'la gente grita',
    'ornaments clink': 'tintinean los adornos',
    'fire crackles': 'crepita el fuego',
    'flames roar and crackle': 'las llamas rugen y crepitan',
    'gurgling': 'gorgoteo',
    'peaceful music': 'música tranquila',
    'cheerful music': 'música alegre',
    'conch blows': 'suena una caracola',
    'chanting': 'cánticos',
    'energetic music': 'música enérgica',
    'arrow swishes': 'una flecha silba',
    'lion roars softly': 'el león ruge suavemente',
    'lion groans softly': 'el león gime suavemente',
    'lion roars': 'el león ruge',
    'bell chimes': 'repica una campana',
    'arrow swishes, bell chimes': 'silba una flecha y repica una campana',
    'smirks': 'sonríe con sorna',
    'crickets chirp': 'cantan los grillos',
    'eerie music': 'música inquietante',
    'bats screech': 'chillan los murciélagos',
    'clattering': 'estrépito',
    'footsteps approach': 'se acercan unos pasos',
    'bows creak': 'crujen los arcos',
    'monkey coos': 'el mono emite sonidos suaves',
    'bow creaks': 'cruje el arco',
    'thud': 'golpe seco',
    'roars': 'rugidos',
    'wood creaks': 'cruje la madera',
    'demon groans': 'el demonio gime',
    'sword swishes, demon screams': 'la espada silba y el demonio grita',
    'demon grunts': 'el demonio gruñe',
    'gentle music': 'música suave',
    'swords clash': 'entrechocan las espadas',
    'anklets chime': 'tintinean las ajorcas',
    'giggling': 'risitas',
    'devotional music': 'música devocional',
    'bell rings': 'suena una campana',
    'comical music': 'música cómica',
    'audience laughs': 'el público ríe',
    'grunts': 'gruñidos',
    'audience laughs hysterically': 'el público ríe a carcajadas',
    'pants': 'jadeos',
    'mysterious music': 'música misteriosa',
    'thuds': 'golpes secos',
    'audience cheers': 'el público vitorea',
    'birds chirp': 'trinan los pájaros',
    'playful music': 'música juguetona',
    'song': 'canción',
    'winds woosh': 'silba el viento',
    'chanting continues': 'continúan los cánticos',
    'ladies laugh': 'las mujeres ríen',
    'indistinct chatter': 'conversaciones indistintas',
    'people laughing': 'la gente ríe',
    'tense music builds up': 'aumenta la música de tensión',
    'sombre music': 'música sombría',
    'metal clanks': 'chirrido metálico',
    'tiger roars': 'el tigre ruge',
    'drums beat': 'suenan los tambores',
    'grunting': 'gruñidos',
    'horn blows': 'suena un cuerno',
    'soldiers grunt': 'los soldados gruñen',
    'bells dong': 'tañen las campanas',
    'celebratory music': 'música festiva',
    'metals clank': 'entrechocan los metales',
    'gulps': 'traga saliva',
    'crowd cheers': 'la multitud vitorea',
    'screams': 'gritos',
    'weapons clank': 'entrechocan las armas',
    'bones crack, Vidyutjeev grunts': 'crujen huesos y Vidyutjeev gruñe',
    'crowd screams': 'la multitud grita',
    'music swells': 'la música aumenta',
    'animal grunts': 'gruñidos de un animal',
    'grunts aggressively': 'gruñe con agresividad',
    'romantic music': 'música romántica',
    'door thuds': 'golpes en la puerta',
    'screeches': 'chillidos',
    'birds screech': 'chillan las aves',
    'dramatic music continues': 'continúa la música dramática',
    'wolves howl': 'aúllan los lobos',
    'music builds': 'la música aumenta',
    'demons grunt': 'los demonios gruñen',
    'laughs': 'risas',
    'blows': 'golpes',
    'deer bleats': 'el ciervo bala',
    'door screeches': 'la puerta chirría',
    'wings flutter, birds screech': 'aleteo de alas y chillidos de aves',
    'flesh squelches, Jatayu screeches': 'sonido húmedo de carne y chillidos de Jatayu',
    'wings flutter': 'aleteo de alas',
    'grunts, coughs': 'gruñidos y tos',
    'sombre music continues': 'continúa la música sombría',
}

def known_annotation(source):
    if not ANNOTATION.fullmatch(source.strip()): return None
    labels=re.findall(r'\[([^\]]+)\]',source)
    keys=[' '.join(s.casefold().split()) for s in labels]
    if any(k not in SOUNDS for k in keys): return None
    return '\n'.join('['+SOUNDS[k]+']' for k in keys)

def reasons(source,target):
    """Reasons for review. source=None is a weaker standalone check."""
    if not isinstance(target,str) or not target.strip() or re.search(r'\n[ \t]*\n',target):
        return ['invalid_text']
    tw=words(target)
    sw=words(source or '')
    flags=[]
    seq_source=_equivalent_sequence(source,0)
    seq_target=_equivalent_sequence(target,1) if seq_source and seq_source[1]>=2 else None
    equivalent_count=None
    equivalent_allowance=None
    if seq_source and seq_source[1]>=2 and seq_target and seq_target[0]==seq_source[0]:
        equivalent_allowance=seq_source[1]
        if seq_target[1]==seq_source[1]:
            equivalent_count=seq_source[1]
        elif seq_target[1]<seq_source[1]:
            flags.append('missing_short_equivalent')
        # For an overlong repeated translation, keep an explicit duplication
        # flag even if the word-level repetition differs.
        else:
            flags.append('duplicated_short_cue')
    target_len=len(target.strip())
    if target_len>500 or (source is not None and target_len>max(110,3*len(source)+20)):
        flags.append('length')
    if len(tw)>=8 and equivalent_count is None:
        for n in range(1,5):
            tr=longest_run(tw,n)
            sr=longest_run(sw,n)
            if tr>=4 and tr>sr+1 and tr*n>=6:
                flags.append('repetition')
                break
        for count in Counter(tw).values():
            if count>=8 and count>=len(tw)*.45 and count>max(Counter(sw).values(),default=0)+2:
                if 'repetition' not in flags: flags.append('repetition')
                break
    if source is not None:
        turns=speaker_turns(source)
        if turns:
            translated_turns=speaker_turns(target)
            if translated_turns is None or len(turns)!=len(translated_turns):
                flags.append('speaker_turn_lost')
            else:
                for original_turn,translated_turn in zip(turns,translated_turns):
                    flags.extend(reasons(original_turn,translated_turn))
            # Whole-cue short-text heuristics can confuse different speakers.
            # All critical global checks above and every turn's QA still run.
            return list(dict.fromkeys(flags))
        if ANNOTATION.fullmatch(source.strip()):
            if not ANNOTATION.fullmatch(target.strip()):
                flags.append('annotation_lost')
            if '?' in target and '?' not in source:
                flags.append('invented_question')
            # A known label is best handled directly on future jobs; an old
            # bracketed paraphrase may be valid, so don't require exact wording.
        if len(sw)<=5 and len(source)<=45:
            allowed_questions=source.count('?')
            if sw and (sw[0] in QUESTION_START or implicit_prefixed_question(source)):
                allowed_questions=max(1,allowed_questions)
            if target.count('?')>allowed_questions:
                flags.append('extra_question')
            if (normalized(target) in GENERIC_QUESTIONS and not QUESTION_WORDS.intersection(sw)
                    and known_conversational_dialogue(source)!=target.strip()):
                flags.append('generic_question')
            if len(tw)>max(8,len(sw)*3+2):
                flags.append('short_expansion')
            # A real repeated utterance can change its number of words
            # between languages ("Get in, get in" -> "Entra, entra").
            # Compare full-utterance repetition counts, not equal token widths.
            def whole_repeats(tokens):
                return max((longest_run(tokens,n) for n in range(1,min(5,len(tokens))+1)
                            if n*longest_run(tokens,n)==len(tokens)),default=1)
            # A repeated phrase followed by a filler/sentence fragment is
            # still genuine repetition. Compare a real run in the original,
            # rather than insisting that the entire cue is identical.
            source_repeats=max((longest_run(sw,n) for n in range(1,min(5,len(sw))+1)),default=1)
            if whole_repeats(tw)>max(1,whole_repeats(sw),source_repeats,equivalent_allowance or 1):
                flags.append('duplicated_short_cue')
    return list(dict.fromkeys(flags))

def validate_pairs(original,translated):
    if len(original)!=len(translated): raise QualityError('Subtitle cue count mismatch')
    for source,target in zip(original,translated):
        if source[:2]!=target[:2]: raise QualityError('Subtitle timing mismatch')
        flags=reasons(source[2],target[2])
        if flags: raise QualityError('Subtitle quality review: cue '+str(source[0])+': '+', '.join(flags))
