"""Allow the existing queue job to pass the explicitly confirmed NAS token.
Patch only the known installed agent, in staging; reject ambiguous layouts.
"""
import ast
import re
import sys
from pathlib import Path

def patch(s):
    tree=ast.parse(s)
    funcs=[n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name=='process_queue']
    if len(funcs)!=1:
        raise ValueError('No se reconoce process_queue')
    f=funcs[0]
    calls=[n for n in ast.walk(f) if isinstance(n,ast.Call) and isinstance(n.func,ast.Name) and n.func.id=='add_verified']
    if len(calls)!=1:
        raise ValueError('No se reconoce la llamada del inicio automatico')
    call=calls[0]
    if any(k.arg=='nas_approval' for k in call.keywords):
        return s
    variables=set()
    for n in ast.walk(f):
        if isinstance(n,ast.Subscript) and isinstance(n.value,ast.Name) and isinstance(n.slice,ast.Constant) and n.slice.value=='torrent_file':
            variables.add(n.value.id)
        elif isinstance(n,ast.Call) and isinstance(n.func,ast.Attribute) and isinstance(n.func.value,ast.Name) and n.func.attr=='get' and n.args and isinstance(n.args[0],ast.Constant) and n.args[0].value=='torrent_file':
            variables.add(n.func.value.id)
    if len(variables)!=1:
        raise ValueError('No se reconoce el registro de la cola')
    job=variables.pop()
    old=ast.get_source_segment(s,call)
    if not old or s.count(old)!=1 or not old.endswith(')'):
        raise ValueError('Llamada ambigua')
    # The existing function may select explicit columns instead of '*'.
    for n in ast.walk(f):
        if isinstance(n,ast.Constant) and isinstance(n.value,str) and 'torrent_file' in n.value and 'file_selection' in n.value and re.search(r'\btorrent_file\s*,|,\s*torrent_file\b',n.value):
            segment=ast.get_source_segment(s,n)
            if segment and 'nas_approval' not in segment:
                replacement=re.sub(r'\bfile_selection\b','file_selection,nas_approval',segment,count=1)
                if s.count(segment)!=1:
                    raise ValueError('Consulta ambigua')
                s=s.replace(segment,replacement,1)
    # Fetching all columns requires no SQL select-list patch.
    s=s.replace(old,old[:-1].rstrip().rstrip(',')+", nas_approval="+job+".get('nas_approval'))",1)
    compile(s,'agent','exec')
    return s

if __name__=='__main__':
    p=Path(sys.argv[1])
    try:
        result=patch(p.read_text(encoding='utf-8-sig'))
    except (ValueError,SyntaxError) as e:
        raise SystemExit(str(e)+'; no se cambio el agente instalado.')
    p.write_text(result,encoding='utf-8')
    print('Comprobacion NAS integrada en la cola.')
