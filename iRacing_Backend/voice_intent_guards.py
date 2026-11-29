"""Small shared semantic exclusions for the legacy measured-answer route."""
import re

VERSION = 2  # Legacy measured-answer routing, separate from local ASR classifier.


def handling_statement(text):
    compact = re.sub(r'\s+', '', text or '').lower()
    # Strategy undercut/overcut and a target being caught are different meanings.
    return bool(re.search(r'언더(?!컷)|오버스티어|오버(?!컷|레이)|미끄러|스핀', compact)
                or re.search(r'(?:코너|회전|앞이|앞쪽이|바깥|밖으로|핸들|조향).*(?:밀려|밀린)', compact))


def finish_fuel_question(text):
    compact = re.sub(r'[\s?.!]+', '', text or '')
    return bool(re.fullmatch(r'(?:이대로|지금)?끝까지(?:갈수(?:있어|있나|있을까|있나요)|버틸수있어|가겠어|가능해)', compact))
