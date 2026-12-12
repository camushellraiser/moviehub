import time
from pathlib import Path
import ctranslate2
from transformers import AutoTokenizer
p=str(Path.home()/'MovieHubTranslator'/'nllb-int8')
tok=AutoTokenizer.from_pretrained(p,src_lang='eng_Latn',local_files_only=True)
engine=ctranslate2.Translator(p,device='cpu',compute_type='int8',intra_threads=4)
lines=["I never thought I would see you again.","What are you doing here?","We need to leave before it gets dark.","I don't know what you're talking about."]*30
def run(lines):
    src=[tok.convert_ids_to_tokens(tok.encode(s)) for s in lines]
    out=engine.translate_batch(src,target_prefix=[['spa_Latn'] for s in src],beam_size=1,max_batch_size=16,max_decoding_length=256)
    return [tok.decode(tok.convert_tokens_to_ids(r.hypotheses[0]),skip_special_tokens=True) for r in out]
run(lines[:4])
start=time.perf_counter()
result=run(lines)
elapsed=time.perf_counter()-start
for a,b in zip(lines[:4],result[:4]): print(a,'=>',b)
print(f'{len(result)} dialogues in {elapsed:.2f} seconds')
print(f'{len(result)/elapsed*60:.1f} dialogues/minute')
print(f'Estimated 1200 dialogues: {1200*elapsed/len(result)/60:.1f} minutes')
