"""Transient, local-only recognition feedback; never changes a command or history."""
import threading
from time import monotonic

CAPTION_SECONDS = 2.5


def scope(context):
    return (context.get('game') or (context.get('identity') or {}).get('game'),
            context.get('run_id') or (context.get('snapshot') or {}).get('run_id'))


class RecognitionCaption:
    def __init__(self, clock=monotonic):
        self.clock=clock
        self.lock=threading.Lock()
        self.current=None
        self.serial=0

    def clear(self):
        with self.lock:
            self.current=None

    def offer(self, text, context):
        if not isinstance(text,str):return False
        text=' '.join(text.split())[:160]
        identity=scope(context)
        if not text or context.get('connected') is not True or identity[0] not in ('iracing','lmu') or not identity[1]:
            return False
        with self.lock:
            self.serial+=1
            self.current={'id':self.serial,'text':text,'scope':identity,'expires':self.clock()+CAPTION_SECONDS}
        return True

    def view(self, context):
        with self.lock:
            row=self.current
            if not row:return None
            remaining=row['expires']-self.clock()
            if remaining<=0 or context.get('connected') is not True or row['scope']!=scope(context):
                self.current=None
                return None
            return {'id':row['id'],'text':row['text'],'remaining_ms':max(1,min(2500,round(remaining*1000)))}


def notify_recognition(coach, text, context):
    observer=getattr(coach,'recognition_listener',None)
    if not callable(observer):return False
    try:
        return bool(observer(text,context))
    except Exception:
        # A visual receipt must never prevent recognition or a pit command.
        return False
