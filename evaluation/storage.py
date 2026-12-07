"""Durable execution evidence, version snapshots and exclusive run ownership."""
import fcntl
import hashlib
import importlib.metadata
import json
import os
import platform
import re
import subprocess
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from .common import plain, save

SECRET_KEYS={'api_key','authorization','access_token','refresh_token','password','secret','credentials','credential','headers'}


def sanitize(value):
    value=plain(value)
    if isinstance(value,dict):
        return {k:('[REDACTED]' if k.lower() in SECRET_KEYS else sanitize(v)) for k,v in value.items()}
    if isinstance(value,list):return [sanitize(v) for v in value]
    return value


class Journal:
    def __init__(self,path,trial_id=None):
        self.path=Path(path)
        self.trial_id=trial_id
    def append(self,kind,**values):
        record={'record_type':kind,'utc':datetime.now(timezone.utc).isoformat(),**sanitize(values)}
        if self.trial_id:record['trial_id']=self.trial_id
        append_jsonl(self.path,record)


def read_journal(path):
    return list(jsonl_rows(path))


def recover(path):
    records=read_journal(path) if isinstance(path,(str,Path)) else path
    events={};metadata={}
    for record in records:
        if record['record_type']=='trial_start':metadata=record
        if record['record_type'] in ('span_start','span_end'):events[record['event']['call_id']]=record['event']
    for event in events.values():
        if event['status']=='running':
            event['status']='interrupted';event['finished']=None
    return metadata,list(events.values())


@contextmanager
def run_lock(path):
    with (Path(path)/'run.lock').open('a+') as stream:
        try:fcntl.flock(stream,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:raise ValueError('Another process owns this run directory.')
        try:
            stream.seek(0);stream.truncate();stream.write(json.dumps({'pid':os.getpid()}));stream.flush()
            yield
        finally:fcntl.flock(stream,fcntl.LOCK_UN)


def trial_files(path):
    return sorted(p for p in Path(path).glob('trial_*.json') if re.fullmatch(r'trial_\d+\.json',p.name))


def runtime(root):
    root=Path(root)
    files={str(p.relative_to(root)):p.read_text() for folder in ('agent','MCP','evaluation')
           for p in sorted((root/folder).rglob('*.py')) if '__pycache__' not in p.parts}
    for relative in ('data/metric_registry.json','data/schema.md','pyproject.toml','uv.lock'):
        p=root/relative
        if p.exists():files[relative]=p.read_text()
    hashes={name:hashlib.sha256(text.encode()).hexdigest() for name,text in files.items()}
    # Scorers may evolve between executions; Agent/tool behavior must remain pinned on resume.
    execution_hashes={k:v for k,v in hashes.items() if k.startswith(('agent/','MCP/')) or k in ('data/metric_registry.json','data/schema.md')}
    packages={}
    for name in ('openai-agents','litellm','mcp','duckdb','pydantic','openai','google-auth'):
        try:packages[name]=importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:packages[name]=None
    def git(*args):
        try:return subprocess.run(['git',*args],cwd=root,capture_output=True,text=True,check=True).stdout.strip()
        except (OSError,subprocess.CalledProcessError):return None
    env_keys=('VERTEXAI_PROJECT','GOOGLE_CLOUD_PROJECT','VERTEXAI_LOCATION','ATTRIBUTION_MODEL','REPORT_MODEL','CRITIC_MODEL','REPORT_REASONING_EFFORT')
    config={key:os.environ.get(key) for key in env_keys}
    return {'captured_at':datetime.now(timezone.utc).isoformat(),'python':platform.python_version(),
            'platform':platform.platform(),'packages':packages,'git_head':git('rev-parse','HEAD'),
            'git_status':git('status','--porcelain'),'source_sha256':hashes,
            'execution_fingerprint':hashlib.sha256(json.dumps({'sources':execution_hashes,'packages':packages,'config':config},sort_keys=True).encode()).hexdigest(),
            'model_environment':config,'source_files':files}


def snapshot(path,root,benchmark):
    path=Path(path);meta=runtime(root)
    save(path/'source_snapshot.json',meta)
    save(path/'benchmark_snapshot.json',benchmark)
    return {k:v for k,v in meta.items() if k!='source_files'}


def trial_id(item):
    return item.get('trial_id') or f"{item['case_id']}__{item['version_id']}__r{item['repeat']}"


def jsonl_rows(path):
    """Only a torn final record is recoverable; interior corruption is an error."""
    path=Path(path)
    if not path.exists():return
    with path.open('rb') as stream:
        line=stream.readline();number=1
        while line:
            following=stream.readline()
            try:yield json.loads(line)
            except (json.JSONDecodeError,UnicodeDecodeError):
                if following:raise ValueError(f'Corrupt JSONL record {path}:{number}')
            line=following;number+=1


def append_jsonl(path,value):
    """Repair an incomplete tail before appending; flush each committed record."""
    path=Path(path)
    with path.open('a+b') as stream:
        stream.seek(0,os.SEEK_END);size=stream.tell()
        if size:
            stream.seek(size-1);newline=stream.read(1)==b'\n'
            end=size-1 if newline else size
            position=end;start=0
            while position:
                count=min(position,65536);position-=count
                stream.seek(position);block=stream.read(count)
                offset=block.rfind(b'\n')
                if offset>=0:start=position+offset+1;break
            stream.seek(start);tail=stream.read(end-start)
            try:json.loads(tail)
            except (json.JSONDecodeError,UnicodeDecodeError):stream.truncate(start)
            else:
                if not newline:stream.seek(0,os.SEEK_END);stream.write(b'\n')
        stream.seek(0,os.SEEK_END)
        stream.write((json.dumps(plain(value),ensure_ascii=False,allow_nan=False)+'\n').encode())
        stream.flush();os.fsync(stream.fileno())


def load_trials(path):
    """Read compact runs and legacy per-trial runs without invoking an Agent."""
    path=Path(path)
    if (path/'trials.jsonl').exists():
        trials={}
        for row in jsonl_rows(path/'trials.jsonl'):trials[trial_id(row)]=row
        return list(trials.values())
    return [json.loads(file.read_text()) for file in trial_files(path)]


def trace_records(path,identity):
    path=Path(path)
    if (path/'traces.jsonl').exists():
        return [r for r in jsonl_rows(path/'traces.jsonl') if r.get('trial_id')==identity]
    for file in trial_files(path):
        item=json.loads(file.read_text())
        if trial_id(item)==identity and file.with_suffix('.trace.jsonl').exists():
            return read_journal(file.with_suffix('.trace.jsonl'))
    return []


class TrialSink:
    """One immutable raw result per trial; scoring updates live in summary.json."""
    def __init__(self,path,item,metadata=None):
        self.path=Path(path);self.item=item;self.metadata=metadata or {};self.written=False
        self.journal=Journal(self.path/'traces.jsonl',trial_id(item))
    def write(self,trial):
        if not self.written:
            append_jsonl(self.path/'trials.jsonl',{**trial,**self.metadata})
            self.written=True


def load_snapshots(path):
    path=Path(path)
    if (path/'snapshots.json').exists():return json.loads((path/'snapshots.json').read_text())
    names={'runtime':'source_snapshot.json','benchmark':'benchmark_snapshot.json',
           'registry':'registry_snapshot.json','reference_evidence':'reference_evidence.json'}
    return {key:json.loads((path/name).read_text()) for key,name in names.items() if (path/name).exists()}


def migrate_legacy(path):
    """Import old evidence idempotently; never delete original files."""
    path=Path(path)
    existing={trial_id(r) for r in jsonl_rows(path/'trials.jsonl')}
    for file in trial_files(path):
        item=json.loads(file.read_text())
        if trial_id(item) not in existing:
            append_jsonl(path/'trials.jsonl',item);existing.add(trial_id(item))
    seen={(r.get('trial_id'),r['record_type'],r.get('event',{}).get('call_id'))
          for r in jsonl_rows(path/'traces.jsonl')}
    for file in sorted(path.glob('trial_*.trace.jsonl')):
        records=read_journal(file)
        start=next((r for r in records if r['record_type']=='trial_start'),None)
        if not start:continue
        identity=trial_id(start['item'])
        for record in records:
            record={**record,'trial_id':identity}
            key=(identity,record['record_type'],record.get('event',{}).get('call_id'))
            if key not in seen:append_jsonl(path/'traces.jsonl',record);seen.add(key)
