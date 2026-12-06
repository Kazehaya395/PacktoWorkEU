"""Generate the first-party module manifest used by native package builds."""
import ast
import hashlib
import importlib.util
import json
from pathlib import Path


def generate(root):
    root=Path(root).resolve();package=root/'packtoworkeu';modules={};symbols=set()
    for path in sorted(package.rglob('*.py')):
        if any(p in ('tests','__pycache__') for p in path.parts):continue
        rel=path.relative_to(root)
        name='.'.join(rel.with_suffix('').parts)
        if name.endswith('.__init__'):name=name[:-9]
        text=path.read_text(encoding='utf-8-sig')
        tree=ast.parse(text,filename=str(rel))
        compile(text,str(rel),'exec',dont_inherit=True)
        modules[name]={'path':rel.as_posix(),'sha256':hashlib.sha256(path.read_bytes()).hexdigest()}
        # Include lazy scanner imports, not just imports reached at startup.
        if 'scanning' not in rel.parts:continue
        for node in ast.walk(tree):
            if not isinstance(node,ast.ImportFrom):continue
            target=node.module or ''
            if node.level:
                parent=name if path.name=='__init__.py' else name.rpartition('.')[0]
                target=importlib.util.resolve_name('.'*node.level+target,parent)
            if target.startswith('packtoworkeu.'):
                for alias in node.names:
                    if alias.name!='*':symbols.add((target,alias.name))
    # Every named internal module must exist in this source distribution.
    for target,symbol in symbols:
        if target not in modules:raise RuntimeError('Missing runtime source module: '+target)
    result={'format':1,'modules':modules,'scanner_imports':[list(x) for x in sorted(symbols)]}
    output=package/'data/runtime_modules.json'
    output.write_text(json.dumps(result,indent=2)+'\n',encoding='utf-8')
    return result


if __name__=='__main__':
    manifest=generate(Path(__file__).resolve().parents[1])
    print('Runtime manifest:',len(manifest['modules']),'modules;',len(manifest['scanner_imports']),'scanner import contracts')
