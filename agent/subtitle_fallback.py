"""Independent, local EN->ES rescue engine. Never sends subtitle text to a server.

The HP agent imports only this stdlib client. A dedicated CPU Python environment
runs Marian/OPUS-MT, so the existing agent and Dell are not upgraded.
"""
import argparse
import hashlib
import json
import logging
import os
from pathlib import Path
import subprocess
import sys

MODEL_ID = 'Helsinki-NLP/opus-mt-en-es'
# HF's automated SafeTensors conversion, pinned to the exact commit and blob
# hash published in the original Helsinki model repository.
MODEL_REVISION = 'fdaddf76f50fcc1583ba42f95965862a7ab30f97'
WEIGHTS_SHA256 = 'b3ecbf954573c2fd95d05d3ad4618baf961793db0da07c2add2e8a3a6cd78d0b'
BASE = Path.home()/'.moviehub'/'translation-fallback'/'v1'
MODEL = BASE/'model'
PYTHON = BASE/'venv'/('Scripts/python.exe' if os.name=='nt' else 'bin/python')
MODEL_FILES = ['config.json','generation_config.json','model.safetensors',
               'source.spm','target.spm','tokenizer_config.json','vocab.json']

def installed():
    return PYTHON.is_file() and all((MODEL/f).is_file() for f in MODEL_FILES)

def candidates(lines):
    """Return zero or more ranked candidates for each source, or None on outage."""
    if not installed():
        return None
    if not 1<=len(lines)<=32 or any(not isinstance(x,str) or not x.strip() or len(x)>2000 for x in lines):
        return None
    env=dict(os.environ,HF_HUB_OFFLINE='1',TRANSFORMERS_OFFLINE='1',
             HF_HUB_DISABLE_TELEMETRY='1',PYTHONUTF8='1')
    try:
        p=subprocess.run([str(PYTHON),'-X','utf8',str(Path(__file__).resolve()),'--translate'],
            input=json.dumps(lines,ensure_ascii=False),encoding='utf-8',capture_output=True,
            timeout=180,check=True,env=env,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        result=json.loads(p.stdout)
        if not isinstance(result,list) or len(result)!=len(lines):
            raise ValueError('Invalid fallback response count')
        if any(not isinstance(row,list) or len(row)>3 or any(not isinstance(t,str) or not t.strip() or len(t)>2000 for t in row) for row in result):
            raise ValueError('Invalid fallback response')
        return result
    except (OSError,subprocess.SubprocessError,ValueError) as exc:
        # Do not log subtitle text, credentials, or stderr from model output.
        logging.warning('Local subtitle fallback unavailable: %s',type(exc).__name__)
        return None

def load_engine():
    import torch
    from transformers import MarianMTModel,MarianTokenizer
    torch.set_num_threads(max(1,min(4,os.cpu_count() or 1)))
    tokenizer=MarianTokenizer.from_pretrained(str(MODEL),local_files_only=True)
    model=MarianMTModel.from_pretrained(str(MODEL),local_files_only=True,
                                       use_safetensors=True,weights_only=True).eval()
    return torch,tokenizer,model

def infer(lines,engine):
    torch,tokenizer,model=engine
    if not isinstance(lines,list) or not 1<=len(lines)<=32 or any(not isinstance(x,str) or not x.strip() or len(x)>2000 for x in lines):
        raise ValueError('Invalid fallback input')
    inputs=tokenizer(lines,return_tensors='pt',padding=True,truncation=False)
    if inputs.input_ids.shape[1]>min(tokenizer.model_max_length,512):
        raise ValueError('Fallback model input too long; source retained')
    with torch.inference_mode():
        tokens=model.generate(**inputs,num_beams=4,num_return_sequences=3,max_new_tokens=192,
                              early_stopping=True,renormalize_logits=True)
    decoded=tokenizer.batch_decode(tokens,skip_special_tokens=True)
    if len(decoded)!=3*len(lines):
        raise ValueError('Unexpected model output')
    return [list(dict.fromkeys(t.strip() for t in decoded[i:i+3] if t.strip()))
            for i in range(0,len(decoded),3)]

def verify_weights():
    path=MODEL/'model.safetensors'
    digest=hashlib.sha256()
    with path.open('rb') as f:
        for chunk in iter(lambda:f.read(1024*1024),b''):
            digest.update(chunk)
    if digest.hexdigest()!=WEIGHTS_SHA256:
        raise RuntimeError('SafeTensors weights checksum mismatch; agent not changed')

def setup():
    # Download only necessary official model files; no subtitles are uploaded.
    from huggingface_hub import snapshot_download
    BASE.mkdir(parents=True,exist_ok=True)
    snapshot_download(MODEL_ID,revision=MODEL_REVISION,local_dir=str(MODEL),allow_patterns=MODEL_FILES)
    verify_weights()
    engine=load_engine()
    outputs=infer(['The door is open.','I do not know.'],engine)
    # A real CPU inference smoke test, not a mocked prediction.
    if not any('puerta' in t.casefold() and 'abiert' in t.casefold() for t in outputs[0]):
        raise RuntimeError('Fallback smoke test: unexpected Spanish output')
    if not any('no' in t.casefold() and ('sé' in t.casefold() or 'saber' in t.casefold()) for t in outputs[1]):
        raise RuntimeError('Fallback smoke test: unexpected Spanish output')
    print('Marian: SafeTensors verificado y prueba real de traduccion superada.',flush=True)

if __name__=='__main__':
    p=argparse.ArgumentParser()
    modes=p.add_mutually_exclusive_group(required=True)
    modes.add_argument('--setup',action='store_true')
    modes.add_argument('--translate',action='store_true')
    args=p.parse_args()
    if args.setup:
        setup()
    else:
        # Runtime offline: only the installer may contact the model repository.
        result=infer(json.loads(sys.stdin.read()),load_engine())
        print(json.dumps(result,ensure_ascii=False),flush=True)
