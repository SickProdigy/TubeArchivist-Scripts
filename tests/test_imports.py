import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from manager import imports

class ImportHelpersTest(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.base=Path(self.temp.name)
        self.source=self.base/'incoming';self.source.mkdir()
        self.env=patch.dict(os.environ,{'IMPORT_ROOTS':json.dumps({'Test':str(self.source)})});self.env.start()
        self.addCleanup(self.env.stop);self.addCleanup(self.temp.cleanup)

    def options(self,**changes):
        result=dict(root='Test',path='',naming='brackets',actions=['create','id','title','date','channel'],
                    channel_id='UC'+'x'*22,uploader='Example',template={'description':None})
        result.update(changes);return result

    def test_complete_pipeline_keeps_media_and_existing_metadata(self):
        old='20170311 (5XtCZ1Fa9ag) Terry (Live).mp4';new='20170311 Terry (Live) [5XtCZ1Fa9ag].mp4'
        (self.source/old).write_bytes(b'unchanged video payload')
        side=self.source/(Path(old).stem+'.info.json');original={'description':'Keep me','tags':['old'],'id':'old'}
        side.write_text(json.dumps(original));side.chmod(0o640)
        plan=imports.plan(self.options());self.assertTrue((self.source/old).exists())
        self.assertEqual(plan['rows'][0]['destination'],new)
        done=[];backup=self.base/'backups';imports.apply(plan,backup,done.append)
        self.assertEqual((self.source/new).read_bytes(),b'unchanged video payload')
        self.assertFalse((self.source/old).exists())
        data=imports.read_json(self.source/(Path(new).stem+'.info.json'))
        self.assertEqual(data['description'],'Keep me');self.assertEqual(data['tags'],['old'])
        self.assertEqual(data['id'],'5XtCZ1Fa9ag');self.assertEqual(data['title'],'20170311 Terry (Live)')
        self.assertEqual(data['upload_date'],'20170311');self.assertEqual(data['uploader'],'Example')
        self.assertEqual(json.loads((backup/side.name).read_text()),original)
        self.assertEqual((self.source/(Path(new).stem+'.info.json')).stat().st_mode&0o777,0o640)
        self.assertEqual(done,[old]);self.assertEqual(imports.plan(self.options())['rows'],[])

    def test_create_metadata_from_template_and_numbered_name(self):
        old='20131003 - 001 - 1okW1RTPZ7Q - TempleOS Hymns #1.mp4'
        (self.source/old).write_bytes(b'video')
        plan=imports.plan(self.options(naming='numbered'))
        imports.apply(plan,self.base/'backups',lambda _:None)
        data=imports.read_json(self.source/'20131003 - 001 - TempleOS Hymns #1 [1okW1RTPZ7Q].info.json')
        self.assertEqual(data['id'],'1okW1RTPZ7Q');self.assertIsNone(data['description'])
        self.assertEqual(data['upload_date'],'20131003')

    def test_collision_refuses_entire_plan(self):
        (self.source/'(5XtCZ1Fa9ag) Title.mp4').write_bytes(b'original')
        (self.source/'Title [5XtCZ1Fa9ag].mp4').write_bytes(b'existing')
        with self.assertRaisesRegex(ValueError,'Destination'):imports.plan(self.options())
        self.assertEqual((self.source/'Title [5XtCZ1Fa9ag].mp4').read_bytes(),b'existing')

    def test_stale_preview_refuses_before_any_mutation(self):
        name='(5XtCZ1Fa9ag) Title.mp4';p=self.source/name;p.write_bytes(b'original')
        plan=imports.plan(self.options());p.write_bytes(b'changed since preview')
        with self.assertRaisesRegex(ValueError,'changed after preview'):
            imports.apply(plan,self.base/'backups',lambda _:None)
        self.assertTrue(p.exists());self.assertFalse((self.base/'backups').exists())

    def test_new_destination_after_preview_refuses(self):
        (self.source/'(5XtCZ1Fa9ag) Title.mp4').write_bytes(b'video')
        plan=imports.plan(self.options());(self.source/'Title [5XtCZ1Fa9ag].info.json').write_text('{}')
        with self.assertRaisesRegex(ValueError,'New file appeared'):
            imports.apply(plan,self.base/'backups',lambda _:None)

    def test_path_traversal_and_symlinks_rejected(self):
        (self.source/'escape').symlink_to(self.base,target_is_directory=True)
        for path in ('..','/tmp','escape'):
            with self.assertRaises(ValueError):imports.directory('Test',path)
        (self.source/'Test.mp4').write_bytes(b'video')
        external=self.base/'external.json';external.write_text('{}')
        (self.source/'Test.info.json').symlink_to(external)
        with self.assertRaises(ValueError):imports.plan(self.options())

    def test_recursive_directories_and_unrelated_files_untouched(self):
        child=self.source/'child';child.mkdir();(child/'Test.mp4').write_bytes(b'video')
        (self.source/'notes.txt').write_text('keep')
        self.assertEqual(imports.browse('Test')['directories'],['child'])
        self.assertEqual(imports.plan(self.options())['rows'],[])

    def test_invalid_date_and_missing_id_warn_without_inventing_values(self):
        (self.source/'20261345 Title (Live).mp4').write_bytes(b'video')
        plan=imports.plan(self.options());data=json.loads(plan['rows'][0]['content'])
        self.assertNotIn('id',data);self.assertNotIn('upload_date',data)
        self.assertIn('No trailing',plan['warnings'][0])
        self.assertEqual(plan['rows'][0]['destination'],'20261345 Title (Live).mp4')

    def test_malformed_existing_json_refuses(self):
        (self.source/'Test.mp4').write_bytes(b'video');(self.source/'Test.info.json').write_text('{invalid')
        with self.assertRaises(ValueError):imports.plan(self.options())

    def test_channel_is_derived_from_existing_url(self):
        (self.source/'Test.info.json').write_text(json.dumps({'uploader_url':'https://www.youtube.com/channel/UC'+'y'*22}))
        plan=imports.plan(self.options(channel_id='',actions=['channel'],naming='keep'))
        self.assertEqual(json.loads(plan['rows'][0]['content'])['channel_id'],'UC'+'y'*22)

if __name__=='__main__':unittest.main()
