"""Patch only the existing stopped-task add and receipt in process_queue."""
import ast
import sys
from pathlib import Path
p=Path(sys.argv[1])
s=p.read_text(encoding='utf-8-sig')
tree=ast.parse(s)
functions=[n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name=='process_queue']
if len(functions)!=1:raise SystemExit('Unexpected agent: process_queue missing.')
f=functions[0]
if 'moviehub_autostart import add_verified, queue_result' in s:
    if s.count('add_verified(local, keyring.get_password(SERVICE, \'bitcomet\'), ')==1 and s.count('queue_result(data)')==1:
        print('Automatic start already installed.');sys.exit(0)
    raise SystemExit('Unexpected previous patch; no changes made.')
calls=[n for n in ast.walk(f) if isinstance(n,ast.Call) and isinstance(n.func,ast.Attribute) and isinstance(n.func.value,ast.Name) and n.func.value.id=='local' and n.func.attr=='post' and '/api/task/bt/add' in (ast.get_source_segment(s,n) or '')]
if len(calls)!=1:raise SystemExit('Unknown add request; no changes made.')
call=calls[0]
if not any(k.arg=='json' and isinstance(k.value,ast.Dict) and any(isinstance(key,ast.Constant) and key.value=='start_later' and isinstance(val,ast.Constant) and val.value is True for key,val in zip(k.value.keys,k.value.values)) for k in call.keywords):
    raise SystemExit('Expected stopped task creation not found.')
assignments=[n for n in ast.walk(f) if isinstance(n,ast.Assign) and len(n.targets)==1 and isinstance(n.targets[0],ast.Tuple) and [getattr(x,'id',None) for x in n.targets[0].elts]==['status','result'] and isinstance(n.value,ast.Tuple) and len(n.value.elts)==2 and isinstance(n.value.elts[0],ast.Constant) and n.value.elts[0].value=='done' and 'BitComet ID:' in (ast.get_source_segment(s,n) or '') and 'data.get' in (ast.get_source_segment(s,n) or '')]
if len(assignments)!=1:raise SystemExit('Unknown queue success result; no changes made.')
oldcall=ast.get_source_segment(s,call)
oldassign=ast.get_source_segment(s,assignments[0])
if not oldcall.startswith('local.post(') or s.count(oldcall)!=1 or s.count(oldassign)!=1:raise SystemExit('Ambiguous source; no changes made.')
s=s.replace(oldcall,"add_verified(local, keyring.get_password(SERVICE, 'bitcomet'), "+oldcall[len('local.post('):],1)
s=s.replace(oldassign,'status, result = queue_result(data)',1)
lines=s.splitlines(keepends=True)
lines.insert(f.lineno-1,'from moviehub_autostart import add_verified, queue_result\n\n')
s=''.join(lines)
compile(s,str(p),'exec')
p.write_text(s,encoding='utf-8')
print('Automatic start patch validated.')
