import io,json,unittest
from unittest.mock import patch
from bot import Panel,UserError

class AuthTests(unittest.TestCase):
    def panel(self):
        p=Panel.__new__(Panel)
        p.s={'panel_url':'https://panel.test','panel_username':'fixture','panel_password':'fixture'}
        p.ctx=None;p.token='expired';p.last_request=0
        return p
    def response(self,result): return io.BytesIO(json.dumps(result).encode())
    def test_reauth_replays_request_once(self):
        p=self.panel(); payload={'username':'fixture'}
        with patch('bot.urllib.request.urlopen',side_effect=[self.response({'type':'no','message':'authentication failed','code':50000}),self.response({'type':'ok','data':{'accessToken':'fresh'}}),self.response({'type':'ok','data':{'id':1}})]) as http,patch('bot.time.sleep'):
            self.assertEqual(p.request('/account/saveAccount',payload),{'id':1})
            self.assertEqual(http.call_count,3)
            self.assertEqual(http.call_args_list[0].args[0].data,http.call_args_list[2].args[0].data)
            self.assertEqual(http.call_args_list[2].args[0].get_header('Authorization'),'Bearer fresh')
    def test_failed_login_does_not_loop(self):
        p=self.panel()
        with patch('bot.urllib.request.urlopen',side_effect=[self.response({'type':'no','message':'authentication failed'}),self.response({'type':'no','message':'authentication failed'})]) as http,patch('bot.time.sleep'):
            with self.assertRaises(UserError):p.request('/account/saveAccount',{'username':'fixture'})
            self.assertEqual(http.call_count,2)
    def test_validation_failure_not_replayed(self):
        p=self.panel()
        with patch('bot.urllib.request.urlopen',return_value=self.response({'type':'no','message':'username already exists'})) as http:
            with self.assertRaises(UserError):p.request('/account/saveAccount',{'username':'fixture'})
            self.assertEqual(http.call_count,1)

if __name__=='__main__':unittest.main()
