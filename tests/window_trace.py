"""Join one session's protocol-8 requests to Perfetto slices and SF transactions."""
import argparse
import csv
import json
from pathlib import Path
import re
import sys

from f05_trace import query, TRANSACTIONS, frames_by_number

UNKNOWN = "unknown"


def read(path):
    if not path.exists():
        return []
    with path.open() as stream:
        return list(csv.DictReader(stream))


def events(rows):
    for row in rows:
        name = row['name']
        if name.startswith('AgentDisplay#'):
            yield dict(re.findall(r'(\w+)=([^ ]+)', name), ts=int(row['ts']),
                       name=name.split()[0].split('#')[1])


def single(values):
    values = set(values)
    return values.pop() if len(values) == 1 else UNKNOWN


def actual(tx, layer, start, stop, target):
    """Count distinct buffer frames seen by SF, only with target corroboration."""
    frames = frames_by_number(tx, layer, start, stop + 1)
    return len(frames) if frames and target in frames else UNKNOWN


def inspect(requests, slices, tx, bounds, healthy):
    marks = list(events(slices))
    for request in requests:
        display, key = request['display'], request['hash']
        budget = [m for m in marks if m['name'] == 'budget' and m.get('d') == display
                  and m.get('id') == key]
        stamps = [m for m in budget if m['stage'] == 'entry']
        out = dict(request=request['request'], display=display, demand=UNKNOWN, epoch=UNKNOWN,
                   layer=UNKNOWN, producer=UNKNOWN, target=UNKNOWN, bound=UNKNOWN,
                   committed=UNKNOWN, produced=UNKNOWN, drawn=UNKNOWN, capture=UNKNOWN,
                   listener=UNKNOWN, written=UNKNOWN, sfFrames=UNKNOWN)
        if len(stamps) != 1 or sum(r['hash'] == key and r['display'] == display
                                   for r in requests) != 1:
            yield out
            continue
        end = stamps[0]['end']
        start = stamps[0]['ts']
        if sum(m.get('d') == display and m.get('end') == end and m.get('stage') == 'entry'
               for m in marks) != 1:
            yield out
            continue
        def stage(name):
            return single(m['ts'] for m in budget if m['stage'] == name and m.get('end') == end)
        stop = stage('written')
        out.update(capture=stage('sfRequest'), listener=stage('listener'), written=stop)
        scoped = [m for m in marks if m.get('d') == display and m.get('end') == end
                  and m['ts'] >= start and (stop == UNKNOWN or m['ts'] <= stop)]
        if out['capture'] == UNKNOWN:
            out['capture'] = single(m['ts'] for m in scoped if m['name'] == 'captureRequested')
        windows = {(m.get('e', UNKNOWN), m['l'], m['p']) for m in scoped
                   if m['name'] in ('frameRequest', 'markerBound', 'markerRejected', 'bufferProduced')}
        if not windows:
            yield out
        for epoch, layer, producer in sorted(windows):
            group = [m for m in scoped if (m.get('e', UNKNOWN), m.get('l'), m.get('p'))
                     == (epoch, layer, producer)]
            target = single(m['f'] for m in group if m['name'] in ('markerBound', 'bufferProduced'))
            def time(name):
                return single(m['ts'] for m in group if m['name'] == name
                              and (name == 'frameRequest' or m.get('f') == target))
            count = UNKNOWN
            if (healthy and len(bounds) == 1 and stop != UNKNOWN and layer.isdigit()
                    and int(bounds[0]['start_ts']) <= start < stop <= int(bounds[0]['end_ts'])
                    and sum(w[1] == layer for w in windows) == 1):
                count = actual(tx, layer, start, stop, target)
            yield dict(out, epoch=epoch, layer=layer, producer=producer, target=target,
                       demand=time('frameRequest'), bound=time('markerBound'),
                       committed=time('transactionCommitted'), produced=time('bufferProduced'),
                       drawn=time('drawn'), sfFrames=count)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('requests', type=Path)
    parser.add_argument('session')
    parser.add_argument('source', type=Path, help='Perfetto trace or exported CSV directory')
    parser.add_argument('--processor', default='trace_processor')
    args = parser.parse_args()
    requests = [r for r in read(args.requests) if r['id'] == args.session]
    if not requests:
        parser.error('no matching session')
    path = args.source
    if path.is_dir():
        slices, tx, bounds = [read(path / f'{name}.csv') for name in ('signals', 'tx', 'bounds')]
        health = path / 'health.csv'
        healthy = health.is_file() and health.stat().st_size > 0 and not read(health)
    else:
        def sql(statement):
            return query(args.processor, path, statement)
        slices = sql("SELECT ts,name FROM slice WHERE name GLOB 'AgentDisplay#*'")
        bounds = sql('SELECT start_ts,end_ts FROM trace_bounds')
        healthy = not sql("SELECT name FROM stats WHERE value>0 AND severity IN ('error','data_loss')")
        tx = sql(TRANSACTIONS) if sql("SELECT name FROM sqlite_master WHERE "
                                     "name='__intrinsic_surfaceflinger_transaction'") else []
    for result in inspect(requests, slices, tx, bounds, healthy):
        print(json.dumps(result))


if __name__ == '__main__':
    main()
