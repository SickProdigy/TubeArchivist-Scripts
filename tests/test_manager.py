import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from manager import app

VIDEO = dict(youtube_id='abcdefghijk', title='Test', channel={'channel_id':'UC'+'x'*22,'channel_name':'Test'}, player={'duration':21601}, vid_type='streams')

class CleanupTest(unittest.TestCase):
    def test_ignore_is_verified_before_delete(self):
        events=[]
        def es(path, method='GET', body=None):
            events.append((path,method))
            if path.startswith('ta_video'):
                raise HTTPError('test',404,'missing',{},None)
            return {'_source':{'status':'ignore'}}
        with patch.object(app,'es',side_effect=es), patch.object(app,'ta',side_effect=lambda *a:events.append(a)):
            app.delete_ignored(VIDEO)
        self.assertEqual(events[0],('ta_download/_doc/abcdefghijk?refresh=true','PUT'))
        self.assertEqual(events[1],('ta_download/_doc/abcdefghijk','GET'))
        self.assertEqual(events[2],('api/video/abcdefghijk/','DELETE'))

    def test_failed_ignore_prevents_deletion(self):
        with patch.object(app,'es',return_value={'_source':{'status':'pending'}}), patch.object(app,'ta') as ta:
            with self.assertRaises(RuntimeError): app.delete_ignored(VIDEO)
            ta.assert_not_called()

    def test_strict_duration_and_channel_scope(self):
        with patch.object(app,'search',return_value=[]) as search:
            app.preview({'channel':'UC'+'x'*22,'type':'streams','hours':6})
            filters=search.call_args.args[1]['bool']['filter']
            self.assertIn({'range':{'player.duration':{'gt':21600}}},filters)
            self.assertIn({'term':{'channel.channel_id':'UC'+'x'*22}},filters)

    def test_pagination_does_not_stop_at_first_page(self):
        first=[{'_source':{'youtube_id':str(i)},'sort':[i]} for i in range(500)]
        with patch.object(app,'es',side_effect=[{'hits':{'hits':first}},{'hits':{'hits':[{'_source':{'youtube_id':'last'},'sort':[500]}]}}]):
            self.assertEqual(len(app.search('ta_video',{'match_all':{}})),501)

if __name__ == '__main__': unittest.main()
