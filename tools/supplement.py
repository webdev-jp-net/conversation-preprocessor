"""Optional comparison after speaker review. Never used as a reference transcript."""
import json
from pathlib import Path

from drive_media import drive_reader, use_default_client
from transcribe import spoken


def supplied(source: Path, explicit=None):
    if explicit is not None:
        return explicit
    if source.parent.name == 'source':
        for name in ('transcript.txt', 'transcript.vtt', 'transcript.srt', 'transcript.drive.json'):
            path = source.with_name(name)
            if path.is_file():
                return path
    return None


def read_text(path):
    if path.name.endswith('.drive.json'):
        spec = json.loads(path.read_text())
        use_default_client()
        size = int(spec['size'])
        read = drive_reader(spec['id'], size, spec['md5'])
        data = read(0, size-1)
        if len(data) != size:
            raise OSError('補助資料の読み取りが不完全です')
    else:
        data = path.read_bytes()
    text = data.decode('utf-8-sig')
    if not text.strip() or '\x00' in text:
        raise ValueError('補助資料の本文を取得できません')
    return text


def compare(path, turns, folder):
    if path is None:
        return {}
    try:
        text = read_text(path)
    except (OSError, ValueError, KeyError, RuntimeError, TypeError) as exc:
        print('補助書き起こしを読み取れないため、一次認識で続行します', type(exc).__name__, flush=True)
        return {}
    material = folder/'comparison.json'
    lines = {str(i): t['text'] for i, t in enumerate(turns, 1) if spoken(t)}
    material.write_text(json.dumps(dict(primary=lines, supplement=text), ensure_ascii=False, indent=2))
    print('COMPARE_TRANSCRIPT', material, flush=True)
    while True:
        try:
            reply = json.loads(input())
            if isinstance(reply, dict) and reply.keys() == {'candidates'}:
                hints = reply['candidates']
                if isinstance(hints, dict) and all(k in lines and isinstance(v,str) and v.strip()
                                                   for k,v in hints.items()):
                    return hints
        except json.JSONDecodeError:
            pass
        print('補助資料との相違を一次認識の行番号で再送してください', flush=True)
