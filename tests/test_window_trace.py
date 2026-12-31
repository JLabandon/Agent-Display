import unittest

from window_trace import inspect, UNKNOWN


class Windows(unittest.TestCase):
    def setUp(self):
        self.requests = [dict(request='abc', display='7', hash='12')]
        self.slices = []
        self.tx = []
        for ts, stage in [(1, 'entry'), (8, 'sfRequest'), (9, 'listener'), (10, 'written')]:
            self.add(ts, f'budget id=12 stage={stage}')

    def add(self, ts, event):
        self.slices.append(dict(ts=ts, name=f'AgentDisplay#{event} d=7 end=100'))

    def window(self, layer):
        for ts, name in enumerate(['frameRequest', 'markerBound', 'transactionCommitted',
                                   'bufferProduced', 'drawn'], 2):
            self.add(ts, f'{name} e=2 l={layer} p=1 f=3')
        self.tx.extend([dict(ts='6', layer_id=layer, frame='3', buffer='42', cached='0')] * 2)

    def rows(self, healthy=True):
        return list(inspect(self.requests, self.slices, self.tx,
                            [dict(start_ts=0, end_ts=11)], healthy))

    def test_two_windows(self):
        self.window('4')
        self.window('5')
        self.tx.append(dict(ts='8', layer_id='5', frame='4', buffer='45', cached='0'))
        self.tx.append(dict(ts='11', layer_id='5', frame='5', buffer='46', cached='0'))
        a, b = self.rows()
        self.assertEqual([a['sfFrames'], b['sfFrames']], [1, 2])
        self.assertEqual([a[k] for k in ('demand', 'bound', 'committed', 'produced',
                                         'drawn', 'capture', 'listener')], [2, 3, 4, 5, 6, 8, 9])

    def test_missing_and_ambiguous(self):
        self.assertEqual(self.rows()[0]['sfFrames'], UNKNOWN)
        self.window('4')
        self.assertEqual(self.rows(False)[0]['sfFrames'], UNKNOWN)
        self.tx[0] = dict(self.tx[0], buffer='123')
        self.assertEqual(self.rows()[0]['sfFrames'], UNKNOWN)
        self.tx.clear()
        self.assertEqual(self.rows()[0]['sfFrames'], UNKNOWN)
        self.requests.append(dict(self.requests[0], request='collision'))
        self.assertTrue(all(r['target'] == UNKNOWN for r in self.rows()))

    def test_current_capture_boundary(self):
        self.slices.pop(1)
        self.add(8, 'captureRequested s=2')
        self.assertEqual(self.rows()[0]['capture'], 8)

    def test_commit_alone(self):
        self.add(2, 'markerBound e=2 l=4 p=1 f=3')
        self.add(3, 'transactionCommitted e=2 l=4 p=1 f=3')
        row, = self.rows()
        self.assertEqual((row['committed'], row['drawn'], row['demand']), (3, UNKNOWN, UNKNOWN))
