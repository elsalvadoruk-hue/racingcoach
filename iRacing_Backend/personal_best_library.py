"""One interruptible offline parser for durable personal records from both games."""
from pathlib import Path
import os
import threading

from analysis_numeric import file_signature
from driver_history_library import _digest
from driver_history_worker import personal_bests_in_process
from personal_bests import GAMES, PersonalBestStore, digest


class PersonalBestLibrary:
    def __init__(self, *, allowed_paths, can_run=None, store_factory=PersonalBestStore,
                 summarize=personal_bests_in_process):
        self.allowed_paths, self.can_run = allowed_paths, can_run
        self.store_factory, self.summarize = store_factory, summarize
        self.lock = threading.RLock()
        self.stop = threading.Event()
        self.thread = None
        self.pending = set()
        self.states = {}

    def status(self, game):
        with self.lock:
            return dict(self.states.get(game, dict(status='IDLE', processed=0, total=0, failed=0, added=0)), game=game)

    def start(self, game):
        if game not in GAMES:
            raise ValueError('Unsupported game')
        with self.lock:
            state = self.status(game)
            if state['status'] in {'QUEUED', 'RUNNING', 'WAITING'}:
                return state
            self.pending.add(game)
            self.states[game] = dict(status='QUEUED', processed=0, total=0, failed=0, added=0)
            if self.thread is None or not self.thread.is_alive():
                self.stop.clear()
                self.thread = threading.Thread(target=self._run, name='personal-best-library', daemon=True)
                self.thread.start()
            return self.status(game)

    def shutdown(self, wait=False, timeout=None):
        self.stop.set()
        if wait and self.thread is not None:
            self.thread.join(timeout)

    def _busy(self):
        try:
            return bool(self.can_run and self.can_run())
        except Exception:
            return True

    def _run(self):
        while not self.stop.is_set():
            with self.lock:
                if not self.pending:
                    self.thread = None
                    return
                game = sorted(self.pending)[0]
                self.pending.remove(game)
                state = self.states[game]
            try:
                paths = {os.path.normcase(str(Path(path).resolve())): Path(path) for path in self.allowed_paths(game)}
                store = self.store_factory()
                cached = store.checkpoints(game)
                with self.lock:
                    state.update(status='RUNNING', total=len(paths))
                for path in paths.values():
                    while not self.stop.is_set():
                        if self._busy():
                            with self.lock:
                                state['status'] = 'WAITING'
                            self.stop.wait(.5)
                            continue
                        with self.lock:
                            state['status'] = 'RUNNING'
                        try:
                            key = digest(os.path.normcase(str(path.resolve())))
                            signature = file_signature(path)
                            if path.suffix.lower() != ('.duckdb' if game == 'lmu' else '.ibt'):
                                break
                            if Path(str(path) + '.wal').exists():
                                break
                            if cached.get(key) == signature[-2:]:
                                break
                            stopped = lambda: self.stop.is_set() or self._busy()
                            source_id = _digest(path, stopped)
                            payload = self.summarize(path, source_id, stopped)
                            if stopped():
                                raise InterruptedError()
                            if file_signature(path) != signature or Path(str(path) + '.wal').exists():
                                raise ValueError('Source changed')
                            checkpoint = (game, key, *signature[-2:])
                            if payload.get('skip_reason') or not payload.get('scope'):
                                store.checkpoint(*checkpoint)
                            else:
                                added = store.remember(payload, checkpoint)
                                with self.lock:
                                    state['added'] += added
                            break
                        except InterruptedError:
                            continue
                        except Exception:
                            with self.lock:
                                state['failed'] += 1
                            break
                    if self.stop.is_set():
                        break
                    with self.lock:
                        state['processed'] += 1
                with self.lock:
                    state['status'] = 'PAUSED' if self.stop.is_set() else 'COMPLETE'
            except Exception:
                with self.lock:
                    state['status'] = 'FAILED'


def register_routes(app, library, context):
    import asyncio
    from typing import Literal
    from fastapi import HTTPException, Query
    from pydantic import BaseModel, Field

    class ContextRequest(BaseModel):
        game: Literal['iracing', 'lmu']
        filename: str = Field(min_length=1, max_length=255)

    @app.post('/api/personal-bests/context')
    async def best_context(body: ContextRequest):
        try:
            scope = await asyncio.to_thread(context, body.game, body.filename)
            if scope is None:
                raise HTTPException(422, '차량과 코스를 확인할 수 없습니다.')
            return {'scope_id': digest(scope), 'game': body.game}
        except HTTPException:
            raise
        except Exception:
            raise HTTPException(503, '최고기록의 차량·코스를 확인하지 못했습니다.') from None

    @app.post('/api/personal-bests/library')
    async def start(game: Literal['iracing', 'lmu'] = 'iracing'):
        return library.start(game)

    @app.get('/api/personal-bests/{scope_id}')
    async def view(scope_id: str, game: Literal['iracing', 'lmu'] = 'iracing'):
        if len(scope_id) != 64 or any(char not in '0123456789abcdef' for char in scope_id):
            raise HTTPException(422, '최고기록 조회 값이 올바르지 않습니다.')
        try:
            result = await asyncio.to_thread(library.store_factory().view, scope_id, game)
            return {**result, 'import': library.status(game)}
        except Exception:
            raise HTTPException(503, '저장된 최고기록을 읽지 못했습니다. 다시 확인하세요.') from None
