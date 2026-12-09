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

class DashboardTest(unittest.TestCase):
    def test_inventory_pages_and_preserves_empty_channels(self):
        def bucket(cid, name, count, size, duration):
            return {'key': {'channel': cid}, 'doc_count': count,
                    'media_size': {'value': size}, 'duration': {'value': duration},
                    'types': {'buckets': {
                        'streams': {'doc_count': 1, 'media_size': {'value': 100}, 'duration': {'value': 150}},
                        'shorts': {'doc_count': 0, 'media_size': {'value': 0}, 'duration': {'value': 0}}}},
                    'name': {'hits': {'hits': [{'_source': {'channel': {'channel_name': name}}}]}}}
        requests=[]
        pages = [
            {'buckets': [bucket('a', 'A', 2, 300, 400)], 'after_key': {'channel': 'a'}},
            {'buckets': [bucket('orphan', 'Orphan', 1, 50, 60)]}]
        def fake_es(path, method, body):
            import copy
            requests.append(copy.deepcopy(body))
            return {'aggregations': {'channels': pages.pop(0)}}
        channels=[{'channel_id':'a','channel_name':'A','channel_subscribed':True},
                  {'channel_id':'empty','channel_name':'Empty','channel_subscribed':False}]
        with patch.object(app,'search',return_value=channels), patch.object(app,'es',side_effect=fake_es):
            rows={r['id']:r for r in app.channel_inventory()}
        self.assertEqual(rows['a']['media_size'],300)
        self.assertEqual(rows['a']['streams_count'],1)
        self.assertEqual(rows['a']['streams_size'],100)
        self.assertEqual(rows['a']['streams_duration'],150)
        self.assertEqual(rows['a']['mixed_percent'],50)
        self.assertEqual(rows['a']['shorts_count'],0)
        self.assertEqual(rows['empty']['mixed_count'],0)
        self.assertEqual(rows['empty']['streams_percent'],0)
        self.assertEqual(rows['orphan']['mixed_count'],1)
        self.assertEqual(requests[0]['aggs']['channels']['aggs']['types']['filters']['filters']['streams'],
                         {'term': {'vid_type': 'streams'}})
        self.assertTrue(rows['a']['subscribed'])
        self.assertEqual(rows['empty']['doc_count'],0)
        self.assertEqual(rows['orphan']['name'],'Orphan')
        self.assertEqual(requests[1]['aggs']['channels']['composite']['after'],{'channel':'a'})

    def test_combined_type_preview_scopes_both_types(self):
        with patch.object(app,'search',return_value=[]) as search:
            app.preview({'channel':'UC'+'x'*22,'type':'streams_shorts'})
        filters=search.call_args.args[1]['bool']['filter']
        self.assertIn({'terms':{'vid_type':['streams','shorts']}},filters)
        self.assertIn({'term':{'channel.channel_id':'UC'+'x'*22}},filters)

    def test_one_stats_failure_keeps_other_sections(self):
        def fake_ta(path):
            if path=='api/stats/watch/': raise RuntimeError('unavailable')
            return {'doc_count':4}
        with patch.object(app,'ta',side_effect=fake_ta), patch.object(app,'channel_inventory',return_value=[]):
            data=app.dashboard()
        self.assertEqual(data['video']['doc_count'],4)
        self.assertEqual(data['channels'],[])
        self.assertIsNone(data['watch'])
        self.assertEqual(list(data['errors']),['watch'])

class ChannelCustomizationsTest(unittest.TestCase):
    def test_explicit_zero_and_false_are_overrides(self):
        channel={'channel_name':'Test','channel_subscribed':True,'channel_overwrites':{
            'subscriptions_live_channel_size':0,'integrate_sponsorblock':False,
            'autodelete_days':0,'download_format':''}}
        config={'subscriptions':{'channel_size':50,'live_channel_size':25,'shorts_channel_size':0},
                'downloads':{'format':'bestvideo+bestaudio','autodelete_days':7,
                             'integrate_sponsorblock':True,'pot_provider_url':'private-secret'}}
        with patch.object(app,'ta',side_effect=[channel,config]):
            result=app.channel_customizations('UC'+'x'*22)
        rows={r['key']:r for r in result['settings']}
        self.assertEqual(rows['subscriptions_live_channel_size']['effective'],0)
        self.assertEqual(rows['subscriptions_live_channel_size']['source'],'channel')
        self.assertIs(rows['integrate_sponsorblock']['effective'],False)
        self.assertEqual(rows['integrate_sponsorblock']['source'],'channel')
        self.assertEqual(rows['autodelete_days']['source'],'channel')
        self.assertEqual(rows['download_format']['effective'],'bestvideo+bestaudio')
        self.assertEqual(rows['download_format']['source'],'global')
        self.assertEqual(rows['subscriptions_shorts_channel_size']['effective'],0)
        self.assertEqual(rows['subscriptions_shorts_channel_size']['source'],'global')
        self.assertEqual(rows['index_playlists']['source'],'default')
        self.assertNotIn('private-secret',str(result))

    def test_global_failure_keeps_custom_settings_and_marks_inheritance_unknown(self):
        channel={'channel_name':'Test','channel_overwrites':{'subscriptions_live_channel_size':0}}
        with patch.object(app,'ta',side_effect=[channel,RuntimeError('offline')]):
            result=app.channel_customizations('UC'+'x'*22)
        rows={r['key']:r for r in result['settings']}
        self.assertFalse(result['global_available'])
        self.assertEqual(rows['subscriptions_live_channel_size']['source'],'channel')
        self.assertEqual(rows['subscriptions_shorts_channel_size']['source'],'unavailable')
        self.assertEqual(rows['index_playlists']['source'],'default')

    def test_null_override_inherits_and_invalid_channel_is_rejected(self):
        channel={'channel_name':'Test','channel_overwrites':{'download_format':None}}
        with patch.object(app,'ta',side_effect=[channel,{'downloads':{'format':'best'}}]) as ta:
            result=app.channel_customizations('UC'+'x'*22)
            self.assertEqual(ta.call_args_list[0].args[0],'api/channel/UC'+'x'*22+'/')
        self.assertEqual(next(r for r in result['settings'] if r['key']=='download_format')['source'],'global')
        with patch.object(app,'ta') as ta:
            with self.assertRaises(ValueError):app.channel_customizations('../settings')
            ta.assert_not_called()

if __name__ == '__main__': unittest.main()
