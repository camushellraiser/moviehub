import os,json,hmac,threading
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from pathlib import Path
import ctranslate2
from transformers import AutoTokenizer
token=os.environ['MOVIEHUB_TRANSLATOR_TOKEN']
if len(token)<32: raise ValueError('Token must have at least 32 characters')
p=str(Path.home()/'MovieHubTranslator'/'nllb-int8')
tok=AutoTokenizer.from_pretrained(p,src_lang='eng_Latn',local_files_only=True)
engine=ctranslate2.Translator(p,device='cpu',compute_type='int8',intra_threads=4)
lock=threading.Lock()
class Handler(BaseHTTPRequestHandler):
    def reply(self,status,data):
        b=json.dumps(data,ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header('Content-Type','application/json')
        self.send_header('Content-Length',str(len(b)))
        self.end_headers()
        self.wfile.write(b)
    def do_POST(self):
        if self.client_address[0]!='192.168.1.92' or not hmac.compare_digest(self.headers.get('Authorization',''),'Bearer '+token):
            return self.reply(403,{'error':'Forbidden'})
        if self.path!='/translate': return self.reply(404,{})
        try:
            n=int(self.headers.get('Content-Length','0'))
            if not 0<n<=65536: return self.reply(400,{})
            payload=json.loads(self.rfile.read(n))
            lines=payload['lines']
            retry=payload.get('retry',False) is True
            if not isinstance(lines,list) or not 1<=len(lines)<=32 or any(not isinstance(s,str) or not 0<len(s)<=2000 for s in lines): return self.reply(400,{})
            with lock:
                src=[tok.convert_ids_to_tokens(tok.encode(s)) for s in lines]
                if any(len(s)>512 for s in src): return self.reply(400,{})
                out=engine.translate_batch(src,target_prefix=[['spa_Latn'] for s in src],beam_size=3 if retry else 1,max_batch_size=16,max_decoding_length=256)
                result=[tok.decode(tok.convert_tokens_to_ids(r.hypotheses[0]),skip_special_tokens=True) for r in out]
            return self.reply(200,{'translations':result})
        except Exception:
            return self.reply(500,{'error':'Translation failed'})
print('MovieHub translator listening on private LAN port 8765',flush=True)
ThreadingHTTPServer(('192.168.1.107',8765),Handler).serve_forever()
