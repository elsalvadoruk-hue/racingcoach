"""Managed, verified custom radio packs. Import never executes model or pack code."""
import base64,hashlib,io,json,os,shutil,stat,threading,uuid,zipfile
from pathlib import Path
from custom_voice_pack_format import inspect_pack,check_audio,audio_mime,validate_manifest,MAX_MANIFEST,ID,ROLES,binding_signature,radio_style,safe_name
from voice_pack_installation import InstallProgress
from builtin_radio import PACKS as BUILTIN_PACKS

def decode_audio(row,data):
    if not row['audio'].endswith('.ogg'):return
    try:
        import soundfile as sf
        with sf.SoundFile(io.BytesIO(data)) as audio:
            if audio.format!='OGG' or audio.subtype!='OPUS' or audio.channels!=1 or audio.samplerate!=24000:raise ValueError('24kHz 모노 Ogg Opus 음성이 아닙니다.')
            frames=0
            while True:
                block=audio.read(24000,dtype='float32')
                if not len(block):break
                frames+=len(block)
                if frames>24000*60:raise ValueError('Opus 음성 길이 제한을 넘었습니다.')
            if abs(frames/24000-row['duration'])>1/24000:raise ValueError('Opus 디코딩 길이가 팩 정보와 다릅니다.')
    except (ImportError,RuntimeError,OSError) as exc:raise ValueError('Ogg Opus 음성을 읽지 못했습니다. 파일 또는 앱의 오디오 도구를 확인하세요.') from exc

class MissingCustomAudio(ValueError):pass
class CustomVoicePacks:
    def __init__(self,root,builtin_root=None):
        self.root=Path(root);self.builtin_root=Path(builtin_root) if builtin_root is not None else None
        self.lock=threading.RLock();self.selections={};self.loaded={};self.installation=InstallProgress();self.generation=0
        from reviewed_radio import ReviewedRadio
        self.reviewed=ReviewedRadio((self.builtin_root or self.root).parent/'reviewed_radio')
    def _reviewed_voice(self,role):
        key=self.selections.get(role)
        return BUILTIN_PACKS[key][1] if self.is_builtin(key) else None
    @property
    def selected(self):return next(iter(self.selections.values()),None)
    @property
    def manifest(self):return self.loaded[self.selected][0] if self.selected else None
    def has_selection(self,role):return role in self.selections
    def _key(self,m):return m['packId']+'@'+m['version']
    def is_builtin(self,key):return self.builtin_root is not None and key in BUILTIN_PACKS
    def _folder(self,key):
        a,sep,b=key.partition('@')
        if not sep or not ID.fullmatch(a) or not ID.fullmatch(b):raise ValueError('커스텀팩 ID가 올바르지 않습니다.')
        root=self.builtin_root if self.is_builtin(key) else self.root
        folder=root/key
        if root.is_symlink() or root.is_junction() or folder.is_symlink() or folder.is_junction() or folder.resolve().parent!=root.resolve():raise ValueError('설치 폴더 밖의 팩은 사용할 수 없습니다.')
        return folder
    def _manifest(self,key):
        file=self._folder(key)/'manifest.json'
        if file.is_symlink() or file.stat().st_size>MAX_MANIFEST:raise ValueError('팩 설명 파일을 확인하세요.')
        m=validate_manifest(json.loads(file.read_text(encoding='utf-8')))
        if self.is_builtin(key):
            role,voice=BUILTIN_PACKS[key]
            if self._key(m)!=key or m.get('targets')!=[role] or radio_style(m)!={'length':'short','voice':voice}:raise ValueError('기본 짧은 무전 정보를 확인하세요.')
        return m
    def install(self,source,progress=None):
        source=Path(source)
        report=progress or (lambda *args,**kwargs:None)
        def counter(stage,total=None,decode=False):
            done=size=0
            def checked(row,data):
                nonlocal done,size
                if decode:decode_audio(row,data)
                done+=1;size+=len(data)
                report(stage,done=done,total=total,bytes_done=size)
            return checked
        with self.lock:
            report('checking',done=0)
            m=inspect_pack(source,counter('checking',decode=True));key=self._key(m);dest=self._folder(key)
            if self.is_builtin(key):raise ValueError('기본 짧은 무전은 설정 → 업데이트의 빠진 음성 받기로 받으세요.')
            total=len({row['audio'] for row in m['entries']})
            report('checking',name=m['name'],done=total,total=total)
            if dest.exists():
                report('verifying',done=0,total=total)
                old=inspect_pack(dest,counter('verifying',total))
                if old!=m:raise ValueError('동일 ID / 버전의 다른 팩이 있습니다. 새 버전으로 내보내세요.')
                return self.describe(old)
            self.root.mkdir(parents=True,exist_ok=True);temp=self.root/('.import-'+uuid.uuid4().hex);temp.mkdir()
            try:
                (temp/'manifest.json').write_text(json.dumps(m,ensure_ascii=False,indent=2),encoding='utf-8')
                report('copying',done=0,total=total);copied=counter('copying',total)
                with zipfile.ZipFile(source) if source.is_file() else _Directory(source) as container:
                    for r in m['entries']:
                        target=temp/r['audio'];target.parent.mkdir(parents=True,exist_ok=True)
                        if not target.exists():
                            data=container.read(r['audio']);check_audio(r,data);target.write_bytes(data);copied(r,data)
                report('verifying',done=0,total=total)
                inspect_pack(temp,counter('verifying',total));temp.rename(dest)
            finally:
                if temp.exists():shutil.rmtree(temp)
            return self.describe(m)
    def describe(self,m):
        from spotter import VARIANTS
        bindings={(r['role'],r['sourceText']) for r in m['entries']}
        missing=[key for key,options in VARIANTS.items() if not any(('spotter',t) in bindings for t in options)]
        style=radio_style(m)
        key=self._key(m);builtin=self.is_builtin(key)
        ready=not builtin or all(not p.is_symlink() and p.is_file() and p.stat().st_size>=100
            for p in (self._folder(key)/name for name in {r['audio'] for r in m['entries']}))
        return {**({'radioStyle':style} if style else {}),**({'builtin':True} if builtin else {}),'key':key,'name':m['name'],'version':m['version'],'entries':len(m['entries']),'schemaVersion':m['schemaVersion'],
                'audioFormat':'Ogg Opus' if any(r['audio'].endswith('.ogg') for r in m['entries']) else 'WAV',
                'missingSpotterKeys':missing,'canSelect':ready,'targets':sorted({r['role'] for r in m['entries']}),'baselineKnown':'catalogBaseline' in m,'mode':'exact-whole-sentence',
                'roles':{role:sum(r['role']==role for r in m['entries']) for role in ('spotter','race','strategy','coach')}}
    def list(self):
        rows=[]
        if self.builtin_root is not None:
            for key in BUILTIN_PACKS:
                try:rows.append(self.describe(self._manifest(key)))
                except (OSError,ValueError,KeyError,TypeError):continue
        if self.root.exists():
            for folder in sorted(self.root.iterdir()):
                if folder.is_dir() and not folder.name.startswith('.'):
                    try:rows.append(self.describe(self._manifest(folder.name)))
                    except (OSError,ValueError,KeyError,TypeError):continue
        return {'packs':rows,'selected':self.selected,'selections':dict(self.selections),'missingPolicy':'prepared-default','scope':'역할별로 설치한 목소리를 선택합니다. 없는 문장은 준비된 기본 음성으로 보완하며 AI 자유 답변은 별도입니다.'}
    def select(self,key):
        """Legacy callers select every role actually included in the pack."""
        if not key:return self.configure({})
        m=self._manifest(key)
        return self.configure({r['role']:key for r in m['entries']})
    def configure(self,selections,progress=None):
        with self.lock:
            if not isinstance(selections,dict) or set(selections)-ROLES or any(not isinstance(v,str) for v in selections.values()):raise ValueError('역할별 목소리 선택이 올바르지 않습니다.')
            loaded={};done=0
            def checked(row,data):
                nonlocal done
                done+=1
                if progress:progress('checking',done=done)
            checks=self._checks()
            for key in set(selections.values()):
                if key in self.loaded:loaded[key]=self.loaded[key];continue
                # A pack whose files are exactly as when it last passed is not read again.
                m,stamp=self._unchanged(key,checks.get(key))
                if m is None:
                    if self.is_builtin(key):self._manifest(key)
                    m=inspect_pack(self._folder(key),checked if progress else None)
                    stamp=self._stamp(key,m)
                    if stamp:checks[key]=stamp;self._save_checks(checks)
                loaded[key]=(m,{(r['role'],r['sourceText']):r for r in m['entries']})
            for role,key in selections.items():
                if not any(r['role']==role for r in loaded[key][0]['entries']):raise ValueError('이 팩에는 선택한 역할의 음성이 없습니다.')
            self.loaded,self.selections=loaded,dict(selections)
            self.generation+=1
    # Every audio file of a pack is hashed when it is selected (seconds for thousands of
    # files, longer on a cold disk). After a pack passes once, its manifest hash and the
    # size and modification time of each file are kept; while those stay the same the
    # next app start skips the reading. Any change, missing file or link reads it all again.
    def _checks_path(self):return self.root.parent/'voice-pack-checks.json'
    def _checks(self):
        try:
            data=json.loads(self._checks_path().read_text(encoding='utf-8'))
            return dict(data.get('packs') or {}) if data.get('version')==1 else {}
        except (OSError,ValueError,AttributeError):return {}
    def _save_checks(self,checks):
        path=self._checks_path();temporary=path.with_name(path.name+'.tmp')
        try:
            path.parent.mkdir(parents=True,exist_ok=True)
            temporary.write_text(json.dumps({'version':1,'packs':checks}),encoding='utf-8');temporary.replace(path)
        except OSError:temporary.unlink(missing_ok=True)
    def _stamp(self,key,m,manifest_bytes=None):
        """Manifest hash plus every file's size and modification time, or None if any is unusable."""
        try:
            folder=self._folder(key);manifest=folder/'manifest.json'
            raw=manifest_bytes if manifest_bytes is not None else manifest.read_bytes()
            names=sorted({safe_name(r['audio']) for r in m['entries']})
            # One lstat per file: a link is refused, and no folder inside the pack may be a link.
            for sub in {Path(name).parent for name in names}-{Path('.')}:
                if (folder/sub).is_symlink() or (folder/sub).is_junction():return None
            stats=[]
            for name in [*names,'manifest.json']:
                info=os.lstat(folder/name)
                if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):return None
                stats.append([name,info.st_size,info.st_mtime_ns])
            return {'manifest':hashlib.sha256(raw).hexdigest(),'files':hashlib.sha256(json.dumps(stats).encode()).hexdigest()}
        except (OSError,ValueError):return None
    def _unchanged(self,key,stamp):
        """The manifest when it and every file are byte-for-byte what passed the full check before."""
        if not stamp:return None,None
        try:
            raw=(self._folder(key)/'manifest.json').read_bytes()
            # The same bytes already passed validate_manifest when the stamp was made.
            if len(raw)>MAX_MANIFEST or hashlib.sha256(raw).hexdigest()!=stamp.get('manifest'):return None,None
            m=json.loads(raw.decode('utf-8-sig'))
        except (OSError,ValueError):return None,None
        return (m,stamp) if self._stamp(key,m,raw)==stamp else (None,None)
    def _row(self,role,text):
        key=self.selections.get(role)
        return key,self.loaded[key][1].get((role,text)) if key else None
    def has(self,role,text):
        with self.lock:
            voice=self._reviewed_voice(role)
            if voice and self.reviewed.has(role,voice,text):return True
            key,row=self._row(role,text)
            return bool(row and (self._folder(key)/row['audio']).is_file())
    def has_binding(self,role,text):
        """Manifest selection, independently of whether its file still exists."""
        with self.lock:
            voice=self._reviewed_voice(role)
            return bool(voice and self.reviewed.has(role,voice,text) or self._row(role,text)[1])
    def audio(self,role,text,*,exact=False):
        with self.lock:
            voice=self._reviewed_voice(role)
            if not exact and voice and self.reviewed.has(role,voice,text):return self.reviewed.audio(role,voice,text)
            key,row=self._row(role,text)
            if not row:raise MissingCustomAudio('커스텀팩에 없는 문장입니다. 이 안내는 생략합니다.')
            data=(self._folder(key)/row['audio']).read_bytes();check_audio(row,data)
            return 'data:'+audio_mime(row)+';base64,'+base64.b64encode(data).decode('ascii')
    def rendition(self,role,text):
        """Retain the chosen bytes, wording and immutable selection provenance."""
        with self.lock:
            key=self.selections.get(role)
            voice=self._reviewed_voice(role)
            if voice and self.reviewed.has(role,voice,text):
                result=self.reviewed.rendition(role,voice,text)
                return {**result,'pack':key,'selection_generation':self.generation}
            key,row=self._row(role,text)
            if not row:raise MissingCustomAudio('커스텀팩에 없는 문장입니다. 이 안내는 생략합니다.')
            path=self._folder(key)/safe_name(row['audio'])
            if path.is_symlink() or not path.resolve().is_relative_to(self._folder(key).resolve()):
                raise ValueError('선택한 팩 밖의 음성은 사용할 수 없습니다.')
            data=path.read_bytes();check_audio(row,data);decode_audio(row,data)
            return {'audio_base64':'data:'+audio_mime(row)+';base64,'+base64.b64encode(data).decode('ascii'),
                    'spoken_text':row['spoken'],'source':'selected_sentence','path':path,'sha256':row['sha256'],
                    'source_text':text,'role':role,'voice':voice,'pack':key,'style':radio_style(self.loaded[key][0]),
                    'clip_id':row.get('id'),'clip_revision':row.get('revision',row.get('clipRevision')),
                    'selection_generation':self.generation}
    def preview(self,key,role=None):
        with self.lock:
            folder=self._folder(key);m=self._manifest(key)
            rows=[r for r in m['entries'] if role is None or r['role']==role]
            if not rows:raise ValueError('이 팩에는 해당 역할의 음성이 없습니다.')
            row=next((r for r in rows if r.get('eventKey')=='test'),rows[0])
            data=(folder/row['audio']).read_bytes();check_audio(row,data)
            return {'text':row['text'],'audio_base64':'data:'+audio_mime(row)+';base64,'+base64.b64encode(data).decode('ascii')}
    def spotter(self,default=None):
        from spotter import VARIANTS
        from race_radio import STATIC_CALLS, WHITE_FLAG_ONLY
        from oval_spotter import OPTIONAL_CLIPS
        with self.lock:
            clips={}
            def prepared_default(text, voice=None):
                if default is None:return None
                digest=hashlib.sha256(json.dumps([voice or default.voice(),__import__('radio_audio').spoken_form(text)],ensure_ascii=False).encode()).hexdigest()
                try:data=(default.directory/(digest+'.mp3')).read_bytes()
                except OSError:return None
                if len(data)>=100:return {'text':text,'spoken':text,'spoken_text':text,'source_text':text,
                    'source':'prepared_default','role':'spotter','voice':voice or default.voice(),
                    'selection_generation':self.generation,'sha256':hashlib.sha256(data).hexdigest(),
                    'audio_base64':base64.b64encode(data).decode('ascii')}
            def selected_choice(text):
                result=self.rendition('spotter',text)
                return {**result,'path':str(result['path']),'text':text,'spoken':result['spoken_text']}
            for key,texts in VARIANTS.items():
                voice=self._reviewed_voice('spotter')
                # The approved blue wording supersedes older group-level takes.
                choices=self.reviewed.choices('spotter',voice,key) if voice and key != 'blue' else []
                choices=[{**choice,'pack':self.selections.get('spotter'),'selection_generation':self.generation} for choice in choices]
                if not choices:choices=[selected_choice(t) for t in texts if self.has_binding('spotter',t)]
                if not choices and default:
                    for text in texts:
                        selected_voice = BUILTIN_PACKS.get(self.selections.get('spotter')) if key == 'blue' else None
                        choice=prepared_default(text, 'ko-KR-Chirp3-HD-'+selected_voice[1] if selected_voice else None)
                        if choice:choices.append(choice)
                if not choices:raise MissingCustomAudio('스포터 기본 음성이 없습니다. 설정 → 업데이트 → 빠진 음성 받기를 완료한 뒤 스포터를 다시 켜세요. 준비되지 않은 상황: '+key)
                clips[key]={**choices[0],'variants':choices}
                if key == 'white' and not any(WHITE_FLAG_ONLY in (c['text'], c.get('source_text')) for c in choices):
                    # Keep the LMU rotation intact. A global white in iRacing must
                    # never fall back to a clip declaring the player's final lap.
                    check_lap, check_game = STATIC_CALLS['white'][:2]
                    by_text = {c['text']: c for c in choices}
                    clips[key]['flag_only'] = (by_text.get(check_game) or prepared_default(WHITE_FLAG_ONLY)
                                               or by_text.get(check_lap) or prepared_default(check_game)
                                               or prepared_default(check_lap))
            # Custom packs may supply only the first repair wording. The second
            # slot is used in the pit and must never fall back to "prepare to pit".
            repair = clips['repair']['variants']
            if len(repair) == 1:
                neutral = repair[0] if repair[0]['text']==VARIANTS['repair'][1] else prepared_default(VARIANTS['repair'][1])
                repair.append(neutral or clips['mandatory_repair']['variants'][0])
            for key,text in OPTIONAL_CLIPS.items():
                choice=(selected_choice(text) if self.has_binding('spotter',text)
                        else prepared_default(text))
                if choice:
                    clips[key]={**choice,'variants':[choice]}
            selected=self.selections['spotter']
            return {'voice':self.loaded[selected][0]['name'],'clips':clips,'cached':True,'custom_pack':selected,'clip_count':sum(len(v['variants']) for v in clips.values())}
    def remove(self,key,delete=False):
        with self.lock:
            if self.is_builtin(key):raise ValueError('기본 짧은 무전은 음성 길이에서 기본으로 전환하세요. 파일은 업데이트에서 관리합니다.')
            folder=self._folder(key)
            self._manifest(key)
            if delete:
                # Verify the final absolute managed path and every child before recursion.
                for item in folder.rglob('*'):
                    if item.is_symlink() or item.is_junction() or not item.resolve().is_relative_to(folder.resolve()):raise ValueError('외부 연결이 있는 설치팩은 삭제하지 않습니다.')
                shutil.rmtree(folder)
            self.configure({r:k for r,k in self.selections.items() if k!=key})
            return self.list()
    def updates(self,key,rows,app_version='unknown'):
        m=self._manifest(key);targets=sorted({r['role'] for r in m['entries']});baseline=m.get('catalogBaseline')
        current={r:{} for r in targets}
        for role,text in rows:
            if role in current:current[role][binding_signature(role,text)]=text
        old={r:set(baseline.get(r,())) for r in targets} if baseline is not None else {}
        new=[{'role':r,'sourceText':text} for r,items in current.items() for sig,text in items.items() if baseline is not None and sig not in old[r]]
        return {'format':'racingcoach-voice-update-v1','packKey':key,'packName':m['name'],'appVersion':app_version,'targetRoles':targets,
                'baselineKnown':baseline is not None,'newCount':len(new),'roles':{r:sum(x['role']==r for x in new) for r in targets},
                'newEntries':new,'catalogBaseline':{r:sorted(items) for r,items in current.items()}}

class _Directory:
    def __init__(self,root):self.root=root
    def __enter__(self):return self
    def __exit__(self,*args):pass
    def read(self,name):return (self.root/name).read_bytes()
