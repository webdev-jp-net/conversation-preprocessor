from pathlib import Path
import json
from transcribe import cer, missing, norm, stamp

root=Path(__file__).resolve().parents[1]/'tests'
def read(path):
    return json.loads(path.read_text())

assert read(root/'logs/metal-failure.json')['status']=='failed'
assert norm('え、え。')==norm('ええ')
assert missing([(1,4)],[dict(start=2,end=3,text='はい')])==[(1,2),(3,4)]
assert stamp(60.001)=='00:01:00,001'
for name,n in [('results/baseline',8),('results/with-keywords',10)]:
    out=root/name
    log=read(out/'processing.json')
    assert log['status']=='complete' and log['reanalyzed']==[0]
    assert log['cer']['final']<=log['cer']['primary']
    r=read(out/'transcript.jsonl')
    assert len(r['candidates'])==n and (out/r['frame']).stat().st_size
    assert r['start']<r['frame_time']<r['end']<=log['duration']
    for c in r['candidates']:
        raw=read(out/c['source'])
        if c['keywords']:
            assert '東京駅' in c['keywords'] and not c['segments']
        else:
            assert c['segments']
            for orig,s in zip(raw['segments'],c['segments']):
                assert abs(orig['start']+c['start']-s['start'])<.001
                assert c['start']-.001<=s['start']<s['end']<=c['end']+.001
        print(c['condition'],c['model'],cer((root/'fixtures/ref.txt').read_text(),c['text']),c['text'])
    for ext in ['md','srt']:
        assert r['text'] in (out/f'transcript.{ext}').read_text()
    print(name,log['cer'],r['reasons'],r['flags'])
