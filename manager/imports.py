"""Previewable GUI equivalents of the offline filename and JSON helpers."""
import json
import os
from pathlib import Path
import re
import stat
from datetime import datetime
import uuid

EXTENSIONS = {'.mp4', '.mkv', '.mov', '.avi', '.webm', '.m4v'}
ACTIONS = {'create', 'id', 'title', 'date', 'channel'}
VID = r'[A-Za-z0-9_-]{11}'


def roots():
    config = json.loads(os.environ.get('IMPORT_ROOTS', '{}'))
    if not isinstance(config, dict) or any(not isinstance(k,str) or not isinstance(v,str) for k,v in config.items()):
        raise ValueError('Invalid folder configuration')
    return {name:Path(path).resolve(strict=True) for name,path in config.items()}


def directory(root, relative):
    base = roots().get(root)
    if base is None or not isinstance(relative,str) or Path(relative).is_absolute() or '..' in Path(relative).parts:
        raise ValueError('Choose a directory inside an available folder')
    current = base
    for part in Path(relative).parts:
        current /= part
        if current.is_symlink():
            raise ValueError('Symlink directories cannot be used')
    resolved = current.resolve(strict=True)
    if not resolved.is_relative_to(base) or not resolved.is_dir():
        raise ValueError('Directory is unavailable')
    return resolved


def browse(root, relative=''):
    folder = directory(root,relative)
    children, videos = [], 0
    for item in folder.iterdir():
        if item.is_symlink():
            continue
        if item.is_dir() and not item.name.startswith('.'):
            children.append(item.name)
        elif item.is_file() and item.suffix.lower() in EXTENSIONS:
            videos += 1
    return dict(root=root,path=relative,directories=sorted(children,key=str.casefold),videos=videos)


def snapshot(path):
    st = path.lstat()
    if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
        raise ValueError('Only regular, non-linked files can be changed: '+path.name)
    return [st.st_dev,st.st_ino,st.st_size,st.st_mtime_ns]


def read_json(path):
    snapshot(path)
    if path.stat().st_size>4*1024*1024:
        raise ValueError('Metadata exceeds 4 MiB: '+path.name)
    value=json.loads(path.read_text())
    if not isinstance(value,dict):
        raise ValueError('Metadata must be a JSON object: '+path.name)
    return value


def filename(name, mode):
    p=Path(name)
    if mode=='keep':
        return name
    if mode=='numbered':
        match=re.fullmatch(r'(\d{8})\s*-\s*(\d+)\s*-\s*('+VID+r')\s*-\s*(.+)',p.stem)
        if not match:
            return name
        date,number,vid,title=match.groups()
        return f'{date} - {number} - {title} [{vid}]{p.suffix}'
    if mode!='brackets':
        raise ValueError('Invalid filename format')
    match=re.search(r'\[('+VID+r')\]|\(('+VID+r')\)',p.stem)
    if not match:
        return name
    vid=match[1] or match[2]
    title=re.sub(r'\s+',' ',p.stem[:match.start()]+' '+p.stem[match.end():]).strip()
    return f'{title} [{vid}]{p.suffix}'


def plan(body):
    root,relative=body.get('root'),body.get('path','')
    folder=directory(root,relative)
    mode=body.get('naming','keep')
    if mode not in ('keep','brackets','numbered'):
        raise ValueError('Choose a filename format')
    actions=body.get('actions',[])
    if not isinstance(actions,list) or any(not isinstance(a,str) or a not in ACTIONS for a in actions):
        raise ValueError('Invalid helper selection')
    template=body.get('template',{})
    if not isinstance(template,dict) or len(json.dumps(template))>65536:
        raise ValueError('Template must be a JSON object smaller than 64 KiB')
    channel=body.get('channel_id','').strip()
    uploader=body.get('uploader','').strip()
    if channel and not re.fullmatch(r'UC[A-Za-z0-9_-]{22}',channel):
        raise ValueError('Enter a 24-character UC channel ID')
    entries=sorted([p for p in folder.iterdir() if not p.is_symlink() and p.is_file()
                    and (p.suffix.lower() in EXTENSIONS or p.name.endswith('.info.json'))],key=lambda p:p.name.casefold())
    if len(entries)>10000:
        raise ValueError('Choose a smaller directory (limit: 10,000 video/JSON files)')
    videos=[p for p in entries if p.suffix.lower() in EXTENSIONS]
    bases=[v.stem for v in videos]
    if len(bases)!=len(set(bases)):
        raise ValueError('Multiple videos share a basename and would use the same sidecar')
    pairs=[(v,folder/(v.stem+'.info.json')) for v in videos]
    pairs += [(None,p) for p in entries if p.name.endswith('.info.json') and p.name[:-10] not in bases]
    rows,warnings=[],[]
    for video,sidecar in pairs:
        source=video.name if video else sidecar.name
        dest=filename(video.name,mode) if video else None
        base=Path(dest).stem if video else sidecar.name[:-10]
        target=base+'.info.json'
        exists=sidecar.exists() or sidecar.is_symlink()
        original=read_json(sidecar) if exists else None
        data=dict(original) if original is not None else dict(template) if 'create' in actions and video else None
        notes=[]
        if data is not None:
            match=re.search(r'\[('+VID+r')\]$',base)
            if 'id' in actions:
                if match: data['id']=match[1]
                else: notes.append('No trailing [11-character ID]; id unchanged')
            title=re.sub(r'\s*\['+VID+r'\]$','',base)
            if 'title' in actions: data['title']=title
            if 'date' in actions:
                day=re.match(r'^(\d{8})',title)
                try:
                    if not day: raise ValueError()
                    datetime.strptime(day[1],'%Y%m%d')
                    data['upload_date']=day[1]
                except ValueError: notes.append('No valid YYYYMMDD prefix; date unchanged')
            if 'channel' in actions:
                found=re.search(r'/channel/(UC[A-Za-z0-9_-]{22})(?:/|$)',str(data.get('uploader_url') or ''))
                cid=channel or (found[1] if found else '')
                if cid:
                    data['channel_id']=cid
                    if channel:
                        data['uploader_id']=cid
                        data['uploader_url']='https://www.youtube.com/channel/'+cid
                    if uploader: data['uploader']=uploader
                else: notes.append('Enter a channel ID or provide uploader_url in metadata')
        elif any(a!='create' for a in actions):
            notes.append('No metadata; select Create missing metadata to create it')
        moves,guards=[],{}
        if video:
            guards[video.name]=snapshot(video)
            if dest!=video.name: moves.append([video.name,dest])
        if exists:
            guards[sidecar.name]=snapshot(sidecar)
            if target!=sidecar.name: moves.append([sidecar.name,target])
        content=json.dumps(data,indent=2,ensure_ascii=False)+'\n' if data is not None and (original is None or data!=original) else None
        if content is not None and not exists:
            if (folder/target).exists() or (folder/target).is_symlink():
                raise ValueError('Metadata destination already exists: '+target)
            guards[target]=None
        if moves or content is not None:
            fields=[k for k in sorted(data or {}) if original is None or k not in original or data[k]!=original[k]]
            rows.append(dict(source=source,destination=dest or target,moves=moves,guards=guards,
                             metadata=target if data is not None else None,content=content,fields=fields,warnings=notes))
        warnings.extend(source+': '+note for note in notes)
    targets=set()
    for row in rows:
        for old,new in row['moves']:
            if (folder/new).exists() or (folder/new).is_symlink() or new in targets:
                raise ValueError('Destination already exists or is duplicated: '+new)
            targets.add(new)
        if row['content'] is not None and row['metadata'] not in {new for _,new in row['moves']}:
            new=row['metadata']
            if new in targets: raise ValueError('Multiple operations target: '+new)
            targets.add(new)
    return dict(root=root,path=relative,directory=str(folder),rows=rows,warnings=warnings,skipped=len(pairs)-len(rows))


def summary(value):
    return dict(root=value['root'],path=value['path'],skipped=value['skipped'],warnings=value['warnings'],
                rows=[{k:v for k,v in row.items() if k!='guards'} for row in value['rows']])


def apply(value, backup_dir, progress):
    folder=directory(value['root'],value['path'])
    if str(folder)!=value['directory']: raise ValueError('Directory changed; preview again')
    rows=value['rows']
    for row in rows:
        for name,expected in row['guards'].items():
            p=folder/name
            if expected is None:
                if p.exists() or p.is_symlink(): raise ValueError('New file appeared: '+name)
            elif snapshot(p)!=expected: raise ValueError('File changed after preview: '+name)
        for old,new in row['moves']:
            if (folder/new).exists() or (folder/new).is_symlink(): raise ValueError('Destination appeared: '+new)
    backup_dir.mkdir(parents=True,exist_ok=False)
    for row in rows:
        for name,guard in row['guards'].items():
            if name.endswith('.info.json') and guard is not None:
                (backup_dir/name).write_bytes((folder/name).read_bytes())
    (backup_dir/'plan.json').write_text(json.dumps(value,indent=2))
    fd=os.open(folder,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
    try:
        for row in rows:
            for name,expected in row['guards'].items():
                if expected is not None and snapshot(folder/name)!=expected:
                    raise ValueError('File changed during run: '+name)
            for old,new in row['moves']:
                os.link(old,new,src_dir_fd=fd,dst_dir_fd=fd,follow_symlinks=False)
                os.unlink(old,dir_fd=fd)
            if row['content'] is not None:
                name=row['metadata']
                old=next((old for old,new in row['moves'] if new==name),name)
                expected=row['guards'].get(old)
                if expected is not None:
                    current=os.stat(name,dir_fd=fd,follow_symlinks=False)
                    if [current.st_dev,current.st_ino,current.st_size,current.st_mtime_ns]!=expected:
                        raise ValueError('Metadata changed during run: '+name)
                temp='.ta-manager-'+uuid.uuid4().hex+'.tmp'
                try:
                    out=os.open(temp,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o644,dir_fd=fd)
                    if expected is not None:
                        os.fchmod(out, stat.S_IMODE(current.st_mode))
                    with os.fdopen(out,'w') as stream:
                        stream.write(row['content']);stream.flush();os.fsync(stream.fileno())
                    if expected is None:
                        os.link(temp,name,src_dir_fd=fd,dst_dir_fd=fd,follow_symlinks=False)
                    else:
                        os.replace(temp,name,src_dir_fd=fd,dst_dir_fd=fd)
                finally:
                    try:
                        os.unlink(temp,dir_fd=fd)
                    except FileNotFoundError:
                        pass
            os.fsync(fd)
            progress(row['source'])
    finally:
        os.close(fd)
