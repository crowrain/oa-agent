import sys,unittest,json
from unittest.mock import patch
from types import SimpleNamespace
from pathlib import Path
sys.path.insert(0,str(Path(__file__).parent))
import agent
class Safety(unittest.TestCase):
 def test_cost(self):
  e={'metal':{'amount':100},'energy':{'amount':250}}
  self.assertTrue(agent.affordable({'metal_cost':100,'energy_cost':250},e))
  self.assertFalse(agent.affordable({'metal_cost':101,'energy_cost':250},e))
  self.assertFalse(agent.affordable({'metal_cost':100},e))
  self.assertFalse(agent.affordable({'metal_cost':-1,'energy_cost':1},e))
  e['energy']['income']=25
  self.assertTrue(agent.affordable({'metal_cost':100,'energy_cost':1000},e))
 def test_catalog_and_owner(self):
  u={'id':1,'type':'ARMCOM','side':'ARM','build':100,'order':'Standby','position':[300,0,500]}
  c={'ARMCOM':{'speed':1,'builds':['ARMSOLAR']},'ARMSOLAR':{'type':'ARMSOLAR','metal_cost':50,'energy_cost':100}}
  e={'metal':{'amount':100},'energy':{'amount':250}}
  self.assertEqual(agent.choose_build('economy',[u],c,e)[1]['type'],'ARMSOLAR')
  c['ARMCOM']['builds'].append('ARMMEX')
  c['ARMMEX']={'type':'ARMMEX','metal_cost':40,'energy_cost':80}
  self.assertEqual(agent.choose_build('economy',[u],c,e,'ARMMEX')[1]['type'],'ARMMEX')
  self.assertIsNone(agent.choose_build('economy',[u],c,e,'ARMLAB'))
  c['ARMCOM']['builds']=[]
  self.assertIsNone(agent.choose_build('economy',[u],c,e))
 def test_bounds(self):
  unit={'position':[34,0,34]}; m={'width':1024,'height':1024}
  self.assertIsNone(agent.safe_point(unit,m,1))
  self.assertEqual(agent.safe_point(unit,m,0),[130,98])
 def test_factory_and_repair(self):
  economy={'metal':{'amount':1000},'energy':{'amount':1000}}
  factory={'id':4,'type':'ARMLAB','build':100,'order':'Standby'}
  builder={'id':1,'type':'ARMCOM','build':100,'order':'Standby'}
  incomplete={'id':8,'type':'ARMSOLAR','build':50,'order':''}
  catalog={'ARMLAB':{'speed':0,'builds':['ARMPW']},'ARMCOM':{'speed':1,'builds':['ARMSOLAR']},'ARMPW':{'type':'ARMPW','speed':1,'metal_cost':50,'energy_cost':50,'weapons':['LASER']}}
  self.assertEqual(agent.choose_factory([factory],catalog,economy)[1]['type'],'ARMPW')
  self.assertIsNone(agent.choose_factory([factory],catalog,economy,'ARMFLASH'))
  self.assertEqual(agent.choose_unfinished_repair([builder,incomplete],catalog)[1]['id'],8)
 def test_controls_preserve_instruction_and_pause(self):
  controls=agent.Controls();controls.set_instruction('  Построить ARMSOLAR  ')
  self.assertEqual(controls.state(),('Построить ARMSOLAR',1,False))
  controls.set_paused(True);self.assertEqual(controls.state(),('Построить ARMSOLAR',1,True))
  controls.set_instruction('');self.assertEqual(controls.state(),('',2,True))
  with self.assertRaises(ValueError): controls.set_instruction('x'*2001)
 def test_player_instruction_is_sent_to_model(self):
  response={'choices':[{'message':{'content':'{"goal":"economy","reason":"Хорошо","build_type":"ARMSOLAR"}'}}]}
  fake=SimpleNamespace(returncode=0,stdout=json.dumps(response).encode(),stderr=b'')
  with patch.object(agent.subprocess,'run',return_value=fake) as run:
   plan,_=agent.query_model({'tick':42},'Построить ARMSOLAR')
  body=json.loads(run.call_args.kwargs['input'])
  content=json.loads(body['messages'][1]['content'])
  self.assertEqual(content['player_instruction'],'Построить ARMSOLAR')
  self.assertEqual(content['game_state']['tick'],42)
  self.assertEqual(plan['build_type'],'ARMSOLAR')
if __name__=='__main__':unittest.main()
