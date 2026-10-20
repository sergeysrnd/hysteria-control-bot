import json,sys,pathlib
sys.path.insert(0,'/opt/hui-client-bot'); from operations import ServerOps
s=json.loads(pathlib.Path('/etc/hui-client-bot/settings.json').read_text()); print(ServerOps(s,None).probe())