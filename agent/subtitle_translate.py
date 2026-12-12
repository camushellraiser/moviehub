"""MovieHub local SRT translator. Non-destructive validation stage."""
import argparse
import json
import re
from pathlib import Path
import urllib.request

TIMING = re.compile(r'^\d{2}:\d{2}:\d{2},\d{3} --> \d{2}:\d{2}:\d{2},\d{3}.*$')
def parse(text):
    blocks=[]
    for block in re.split(r'\n[ \t]*\n', text.strip()):
        lines=block.splitlines()
        if len(lines)<3 or not lines[0].isdigit() or not TIMING.fullmatch(lines[1]):
            raise ValueError('Invalid SRT block')
        blocks.append((lines[0],lines[1],'\n'.join(lines[2:])))
    return blocks

_engine=None
def translate(batch):
    global _engine
    import keyring, requests, time
    token=keyring.get_password('MovieHub Agent AL','translator_token')
    if token:
        with requests.Session() as session:
            session.trust_env=False
            while True:
                try:
                    r=session.post('http://192.168.1.107:8765/translate',headers={'Authorization':'Bearer '+token},json={'lines':batch},timeout=60)
                    r.raise_for_status()
                    result=r.json()['translations']
                    if not isinstance(result,list) or len(result)!=len(batch) or any(not isinstance(x,str) or not x.strip() or re.search(r'\n\s*\n',x) for x in result): raise ValueError('Invalid remote translation')
                    return result
                except (requests.ConnectionError,requests.Timeout):
                    print('Dell no disponible; reintento en 30 segundos',flush=True)
                    time.sleep(30)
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
        tokens=model.generate(**inputs,forced_bos_token_id=tokenizer.convert_tokens_to_ids('spa_Latn'),max_new_tokens=256,num_beams=1)
    result=tokenizer.batch_decode(tokens,skip_special_tokens=True)
    if len(result)!=len(batch) or any(not x.strip() or re.search(r'\n\s*\n',x) for x in result): raise ValueError('Invalid translation')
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
    stem=re.sub(r'[._-](en|eng|english)$','',source.stem,flags=re.I)
    target=source.with_name(stem+'.es-MX.srt')
    with target.open('x',encoding='utf-8') as f: f.write(output)
    print('Validated structure:',target)
    print('Original retained for quality review and torrent integrity.')
if __name__=='__main__': main()
