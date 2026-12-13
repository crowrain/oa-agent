"""Local strategy agent for Open Annihilation's MCP interface."""
import argparse
import concurrent.futures
import collections
import json
import math
import os
import queue
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

MODEL = 'Ciru-MASTERCLASS-Qwen4-35B-A3B-DFlash2-1M'
URL = os.environ.get('OA_AGENT_MODEL_URL', 'http://192.168.1.141:8080/v1/chat/completions')
GOALS = {'economy', 'army', 'scout', 'attack', 'hold'}

class MCP:
    def __init__(self, process):
        self.process = process
        self.lock = threading.Lock()
        self.messages = queue.Queue()
        def read_messages():
            for line in process.stdout: self.messages.put(line)
            self.messages.put(None)
        threading.Thread(target=read_messages,daemon=True).start()
        self.counter = 0
        self.call('initialize', {'protocolVersion': '2025-06-18', 'capabilities': {}, 'clientInfo': {'name':'oa-local-agent','version':'0.1'}})
        self.send({'jsonrpc':'2.0','method':'notifications/initialized'})
    def send(self, message):
        self.process.stdin.write(json.dumps(message, separators=(',', ':'))+'\n')
        self.process.stdin.flush()
    def call(self, method, params):
        with self.lock:
            self.counter += 1
            seq = self.counter
            self.send({'jsonrpc':'2.0','id':seq,'method':method,'params':params})
            while True:
                try: line = self.messages.get(timeout=40)
                except queue.Empty: raise TimeoutError('game MCP did not answer') from None
                if not line: raise RuntimeError('game MCP stream closed')
                msg = json.loads(line)
                if msg.get('id') != seq: continue
                if 'error' in msg: raise RuntimeError(str(msg['error']))
                return msg['result']
    def tool(self, name, args=None):
        result = self.call('tools/call', {'name':name,'arguments':args or {}})
        text = result['content'][0]['text']
        if result.get('isError'): raise RuntimeError(name+': '+text)
        return json.loads(text)

def query_model(snapshot, instruction=''):
    messages = [
      {'role':'system','content':'You are the strategic planner for a real-time strategy game. Take the player_instruction into account when choosing a priority, as far as the game state and controller permit. Explain your choice in Russian in at most one short sentence. Return only JSON: {"goal":"economy|army|scout|attack|hold","build_type":null,"reason":"short explanation"}. For economy, build_type must be null or a supported basic land structure: ARMSOLAR, ARMMEX, ARMLAB, ARMVP, CORSOLAR, CORMEX, CORLAB or CORVP. For army you may set build_type to a type from build_options; otherwise use null. Never invent commands. The controller handles tactical actions.'},
      {'role':'user','content':json.dumps({'game_state':snapshot,'player_instruction':instruction},ensure_ascii=False,separators=(',',':'))}]
    body=json.dumps({'model':MODEL,'messages':messages,'temperature':0.1,'max_tokens':256,'chat_template_kwargs':{'enable_thinking':False}}).encode()
    started=time.monotonic()
    # Do not send the local game's state to a configured HTTP proxy.
    flags=getattr(subprocess,'CREATE_NO_WINDOW',0)
    response=subprocess.run(['curl.exe','--noproxy','*','--fail-with-body','--silent','--show-error','--max-time','25','-H','Content-Type: application/json','--data-binary','@-',URL],input=body,capture_output=True,timeout=27,creationflags=flags)
    if response.returncode != 0:
        raise RuntimeError('model request failed: '+response.stderr.decode('utf-8','replace')[:1000]+' '+response.stdout.decode('utf-8','replace')[:1000])
    if len(response.stdout)>1024*1024: raise ValueError('model response is too large')
    try: data=json.loads(response.stdout)
    except (ValueError,UnicodeDecodeError) as error:
        raise ValueError('invalid model HTTP JSON: '+response.stdout[:1000].decode('utf-8','replace')) from error
    content=(data['choices'][0]['message'].get('content') or '').strip()
    fenced=re.fullmatch(r'```(?:json)?\s*(\{.*\})\s*```',content,flags=re.DOTALL|re.IGNORECASE)
    if fenced: content=fenced.group(1)
    try: result=json.loads(content)
    except ValueError as error:
        raise ValueError('invalid model decision JSON: '+content[:1000]) from error
    if not isinstance(result,dict) or set(result)-{'goal','reason','build_type'} or result.get('goal') not in GOALS or not isinstance(result.get('reason'),str) or len(result['reason'])>300:
        raise ValueError('invalid strategy response')
    preferred=result.get('build_type')
    if preferred is not None and (not isinstance(preferred,str) or not re.fullmatch(r'[A-Za-z0-9_]{1,31}',preferred)):
        raise ValueError('invalid build type')
    return result, time.monotonic()-started

def affordable(product, economy):
    for key in ('metal','energy'):
        cost=product.get(key+'_cost')
        resource=economy.get(key) or {}
        available=resource.get('amount')
        income=resource.get('income',0)
        expense=resource.get('expense',0)
        if isinstance(cost,bool) or not isinstance(cost,int) or cost<0 or any(isinstance(v,bool) or not isinstance(v,(int,float)) or not math.isfinite(v) for v in (available,income,expense)):
            return False
        # TA spends over time. Require a small reserve and enough projected
        # resources over two minutes; the engine still paces construction.
        if available < min(cost, 50 if key=='metal' else 200) or available+120*max(0,income-expense)<cost:
            return False
    return True

def choose_build(goal, mine, catalog, economy, preferred=None):
    """Choose stock-game actions only when their catalog and costs are present."""
    owned=[u for u in mine if u.get('build')==100]
    counts={}
    for unit in mine:
        kind=unit['type'].upper(); counts[kind]=counts.get(kind,0)+1
    for builder in owned:
        record=catalog.get(builder['type'].upper(),{})
        builds=[x.upper() for x in record.get('builds',[])]
        if not builds or builder.get('order') not in ('Standby','',None): continue
        prefix=builder.get('side','').upper()
        if prefix not in ('ARM','CORE'): continue
        prefix='COR' if prefix=='CORE' else prefix
        priorities=([('SOLAR',2),('MEX',2),('LAB',1),('VP',1)] if goal=='economy' else [('LAB',1),('VP',1),('SOLAR',2),('MEX',2)])
        if preferred:
            priorities=[(suffix,5) for suffix,_ in priorities if prefix+suffix == preferred.upper()]
        for suffix,limit in priorities:
            for name in builds:
                product=catalog.get(name)
                if name != prefix+suffix or counts.get(name,0)>=limit or not product or not affordable(product,economy): continue
                if record.get('speed',0)<=0: continue
                return builder,product
    return None

def safe_point(builder, info, attempt):
    x,_,z=builder['position']; offsets=[(96,64),(-96,64),(96,-64),(-96,-64),(160,96),(-160,96),(160,-96),(-160,-96)]
    dx,dz=offsets[attempt%len(offsets)]; x+=dx; z+=dz
    return [x,z] if 32<=x<info['width']-32 and 32<=z<info['height']-32 else None

def choose_factory(mine, catalog, economy, preferred=None):
    for unit in mine:
        record=catalog.get(unit['type'].upper(),{})
        if unit.get('build') != 100 or record.get('speed',0) != 0 or unit.get('order') not in ('Standby','',None):
            continue
        choices=list(record.get('builds',[]))
        if preferred: choices=[name for name in choices if name.upper()==preferred.upper()]
        for name in choices:
            product=catalog.get(name.upper())
            if not product or product.get('speed',0)<=0 or not affordable(product,economy): continue
            if any(w.upper() not in ('','NOWEAPON') for w in product.get('weapons',[])):
                return unit, product
    return None

def has_factory(mine, catalog):
    for unit in mine:
        record=catalog.get(unit['type'].upper(),{})
        if unit.get('build')==100 and record.get('speed',0)==0 and any(catalog.get(name.upper(),{}).get('speed',0)>0 for name in record.get('builds',[])):
            return True
    return False

def choose_unfinished_repair(mine, catalog):
    unfinished=[u for u in mine if 0 <= u.get('build',100) < 100]
    for unit in mine:
        record=catalog.get(unit['type'].upper(),{})
        if unit.get('build')==100 and unit.get('order') in ('Standby','',None) and record.get('speed',0)>0 and record.get('builds'):
            target=next((x for x in unfinished if x['id'] != unit['id']),None)
            if target: return unit,target
    return None

def strategy_snapshot(status, mine, visible, types, map_info, events):
    local=status['local_player']; p=next(p for p in status['players'] if p['slot']==local)
    buildables={}
    for unit in mine:
        t=types.get(unit['type'].upper(),{})
        if t.get('builds'):
            buildables[unit['type']]=[{'type':name,'metal_cost':types.get(name.upper(),{}).get('metal_cost'),'energy_cost':types.get(name.upper(),{}).get('energy_cost')} for name in t['builds']]
    allies=set(p.get('allies') or []) | {local}
    mapped={k:map_info.get(k) for k in ('name','width','height','cell')}
    mapped['metal_rich_cells']=sorted(map_info.get('metal') or [],key=lambda item:item.get('amount',0),reverse=True)[:32]
    return {'tick':status['tick'],'map':mapped,'economy':p['economy'],'own_units':mine,'visible_enemies':[u for u in visible if u['owner'] not in allies and u.get('shown')], 'build_options':buildables,'events':events[-30:]}

class Controls:
    def __init__(self):
        self.lock=threading.Lock(); self.instruction=''; self.revision=0
        self.paused=False; self.messages=queue.Queue(); self.stopped=threading.Event()
    def set_instruction(self, text):
        text=text.strip()
        if len(text)>2000: raise ValueError('Указание должно быть не длиннее 2000 символов')
        with self.lock:
            self.instruction=text; self.revision+=1
    def set_paused(self, paused):
        with self.lock: self.paused=paused
    def state(self):
        with self.lock: return self.instruction,self.revision,self.paused

def run_agent(args, controls=None):
    root=Path(args.work_dir).resolve();root.mkdir(parents=True,exist_ok=True)
    for name in ('logs','user'): (root/name).mkdir(exist_ok=True)
    prefs=root/'preferences.conf';prefs.write_text('open-annihilation-preferences 1\n"open-annihilation.update-check" "never"\n"open-annihilation.content-updates" "never"\n',encoding='utf-8')
    env=os.environ.copy()
    if args.headless: env.update(SDL_VIDEO_DRIVER='dummy',SDL_AUDIO_DRIVER='dummy',SDL_RENDER_DRIVER='software')
    cmd=[str(Path(args.game).resolve()),'--mcp','--game-dir',args.game_dir,'--skip-intro','--preferences-file',str(prefs),'--user-folder',str(root/'user'),'--log-dir',str(root/'logs')]
    proc=subprocess.Popen(cmd,cwd=root,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,text=True,encoding='utf-8',errors='replace',env=env,bufsize=1)
    out=(root/'decisions.jsonl').open('a',encoding='utf-8',buffering=1)
    def log(kind, **fields):
        out.write(json.dumps({'time':time.time(),'kind':kind,**fields},ensure_ascii=False)+'\n')
        if controls and kind in ('decision','model_error','order','order_error','discarded','stopped','instruction'):
            controls.messages.put((kind,fields))
    pool=concurrent.futures.ThreadPoolExecutor(max_workers=1); future=None; goal=None; preferred=None; last_request=0; last_action=0; attempt=0; last_event=0; begin=time.monotonic(); catalog={}; map_info=None; recent_events=collections.deque(maxlen=100); generation=0
    stopped=controls.stopped if controls else threading.Event()
    if not args.headless and not controls:
        def wait_for_stop():
            try: input(); stopped.set()
            except EOFError: pass
        threading.Thread(target=wait_for_stop,daemon=True).start()
    mcp=None
    try:
        mcp=MCP(proc)
        if args.auto_start:
            for screen,control,nextscreen in [('main_menu','SINGLE','single_player'),('single_player','Skirmish','skirmish'),('skirmish','Start','match')]:
                mcp.tool('ui.wait',{'screen':screen,'timeout_ms':30000});mcp.tool('ui.click',{'name':control,'expect_screen':screen});mcp.tool('ui.wait',{'screen':nextscreen,'timeout_ms':30000})
        print('Агент запущен. Закройте игру для выхода.',flush=True)
        if controls: controls.messages.put(('status',{'text':'Игра запущена; ожидание первого решения модели.'}))
        seen_revision=0
        while not args.duration or time.monotonic()-begin<args.duration:
            if stopped.is_set():
                log('stopped',reason='operator'); print('Управление отключено. Игра продолжает работать.',flush=True)
                while proc.poll() is None: time.sleep(1)
                break
            status=mcp.tool('game.status')
            if not status.get('in_match') or status.get('game_over'):
                map_info=None;catalog={};goal=None;preferred=None;recent_events.clear()
                time.sleep(1);continue
            if any(p.get('status') not in ('local','computer') for p in status.get('players',[])):
                raise RuntimeError('autonomous control is limited to single-player matches')
            if map_info is None:
                if mcp.tool('game.info').get('mod') is not None:
                    raise RuntimeError('this prototype supports only the base game')
                generation+=1;map_info=mcp.tool('map.info',{'cell':128}); alltypes=mcp.tool('units.types')['types'];catalog={t['type'].upper():t for t in alltypes};log('catalog',types=len(catalog),map=map_info['name'])
                if args.stage!='observe' and not all('metal_cost' in t and 'energy_cost' in t for t in alltypes):
                    raise RuntimeError('game does not report build costs; control is disabled')
            mine=mcp.tool('units.list',{'owner':'me'}).get('units',[]); visible=mcp.tool('units.list').get('units',[])
            events=mcp.tool('events.read',{'after':last_event});last_event=events.get('next',last_event)
            for event in events.get('events',[]): recent_events.append(event); log('event',event=event)
            snapshot=strategy_snapshot(status,mine,visible,catalog,map_info,list(recent_events));log('observation',tick=status['tick'],mine=mine,enemies=snapshot['visible_enemies'],economy=snapshot['economy'])
            now=time.monotonic()
            instruction,revision,paused=controls.state() if controls else ('',0,False)
            if revision != seen_revision:
                seen_revision=revision;last_request=0
                log('instruction',text=instruction)
            if future and future.done():
                try:
                    plan,elapsed=future.result()
                    available={item['type'].upper() for choices in snapshot['build_options'].values() for item in choices}
                    candidate=plan.get('build_type')
                    if candidate and candidate.upper() not in available: raise ValueError('model named an unavailable build type')
                    # The construction planner currently knows only these
                    # land structures; do not silently substitute another
                    # building when the model asks for something else.
                    supported={side+suffix for side in ('ARM','COR') for suffix in ('SOLAR','MEX','LAB','VP')}
                    if candidate and plan['goal']=='economy' and candidate.upper() not in supported:
                        raise ValueError('requested economy building is not supported by this controller')
                    if request_generation==generation and request_revision==revision and now-requested<35: goal=plan['goal'];preferred=candidate;log('decision',tick=status['tick'],plan=plan,seconds=elapsed)
                    else: log('discarded',reason='stale model response')
                except Exception as exc: log('model_error',error=str(exc))
                future=None
            if future is None and now-last_request>=30:
                future=pool.submit(query_model,snapshot,instruction) if controls else pool.submit(query_model,snapshot)
                requested=now;last_request=now;request_generation=generation;request_revision=revision
            if args.stage!='observe' and goal and not paused and now-last_action>=8:
                economy=snapshot['economy']; repair=choose_unfinished_repair(mine,catalog) if goal in ('economy','army') else None
                choice=choose_build(goal,mine,catalog,economy,preferred) if goal in ('economy','army') and not repair and not (goal=='army' and has_factory(mine,catalog)) else None
                factory=choose_factory(mine,catalog,economy,preferred) if args.stage=='full' and goal=='army' and not choice else None
                if repair:
                    unit,target=repair
                    try: log('order',tick=status['tick'],goal=goal,result=mcp.tool('orders.issue',{'units':[unit['id']],'kind':'repair','target':target['id']}))
                    except Exception as exc: log('order_error',error=str(exc))
                    last_action=now
                elif choice:
                    builder,product=choice;point=safe_point(builder,map_info,attempt);attempt+=1
                    if point:
                        try:
                            result=mcp.tool('orders.issue',{'units':[builder['id']],'kind':'build','type':product['type'],'point':point,'facing':0});log('order',tick=status['tick'],goal=goal,unit=builder['id'],product=product['type'],point=point,result=result)
                        except Exception as exc: log('order_error',error=str(exc))
                        last_action=now
                elif factory:
                    unit,product=factory
                    try:
                        result=mcp.tool('orders.issue',{'units':[unit['id']],'kind':'factory','type':product['type'],'count':1})
                        log('order',tick=status['tick'],goal=goal,unit=unit['id'],product=product['type'],result=result)
                    except Exception as exc: log('order_error',error=str(exc))
                    last_action=now
                elif args.stage=='full' and goal in ('scout','attack'):
                    own=[u for u in mine if catalog.get(u['type'].upper(),{}).get('speed',0)>0 and not u['type'].upper().endswith('COM') and u.get('order') in ('Standby','',None)]
                    enemies=snapshot['visible_enemies']
                    if own and goal=='attack' and enemies:
                        try: log('order',goal=goal,result=mcp.tool('orders.issue',{'units':[u['id'] for u in own[:64]],'kind':'attack','target':enemies[0]['id']}))
                        except Exception as exc: log('order_error',error=str(exc))
                        last_action=now
                    elif own and goal=='scout':
                        scout=own[0]; x,_,z=scout['position']; corners=[(128,128),(map_info['width']-128,128),(map_info['width']-128,map_info['height']-128),(128,map_info['height']-128)]
                        target=corners[attempt%len(corners)];attempt+=1
                        if all(v>=0 for v in target):
                            try: log('order',goal=goal,result=mcp.tool('orders.issue',{'units':[scout['id']],'kind':'move','point':list(target)}))
                            except Exception as exc: log('order_error',error=str(exc))
                            last_action=now
            time.sleep(1)
    except KeyboardInterrupt: log('stopped',reason='keyboard interrupt')
    finally:
        pool.shutdown(wait=False,cancel_futures=True)
        try:
            if mcp is not None: mcp.tool('game.quit')
        except Exception: pass
        try: proc.wait(timeout=10)
        except subprocess.TimeoutExpired: proc.terminate()
        out.close()
def run_window(args):
    import tkinter as tk
    from tkinter import ttk
    from tkinter.scrolledtext import ScrolledText
    controls=Controls()
    window=tk.Tk(); window.title('Open Annihilation — управление агентом'); window.geometry('720x560')
    frame=ttk.Frame(window,padding=10); frame.pack(fill='both',expand=True)
    status=tk.StringVar(value='Запуск игры…')
    ttk.Label(frame,textvariable=status).pack(anchor='w')
    ttk.Label(frame,text='Указание модели (сохраняется до изменения или очистки):').pack(anchor='w',pady=(10,2))
    entry=tk.Text(frame,height=4,wrap='word'); entry.pack(fill='x')
    buttons=ttk.Frame(frame); buttons.pack(fill='x',pady=6)
    pause_label=tk.StringVar(value='Приостановить новые приказы')
    history=ScrolledText(frame,wrap='word',state='disabled'); history.pack(fill='both',expand=True)
    def append(text):
        history.configure(state='normal');history.insert('end',text+'\n\n');history.see('end');history.configure(state='disabled')
    def send():
        try:
            text=entry.get('1.0','end-1c').strip();controls.set_instruction(text)
            status.set('Указание отправлено; ожидается новое решение модели.')
            append('Вы: '+(text or '(указание очищено)'))
        except ValueError as exc: status.set(str(exc))
    def toggle():
        _,_,paused=controls.state();controls.set_paused(not paused)
        pause_label.set('Возобновить приказы' if not paused else 'Приостановить новые приказы')
        status.set('Новые приказы приостановлены; текущие приказы юнитов продолжаются.' if not paused else 'Выдача новых приказов возобновлена.')
    ttk.Button(buttons,text='Отправить указание',command=send).pack(side='left')
    ttk.Button(buttons,textvariable=pause_label,command=toggle).pack(side='left',padx=8)
    def worker():
        try: run_agent(args,controls)
        except Exception as exc: controls.messages.put(('fatal',{'text':str(exc)}))
        finally: controls.messages.put(('finished',{}))
    threading.Thread(target=worker,daemon=False).start()
    def refresh():
        while True:
            try: kind,data=controls.messages.get_nowait()
            except queue.Empty: break
            if kind=='decision':
                plan=data['plan'];append('Модель: '+str(plan.get('reason',''))+'\nЦель: '+str(plan.get('goal'))+'; постройка: '+str(plan.get('build_type') or 'не задана'))
                status.set('Последнее решение модели принято.')
            elif kind in ('model_error','order_error','fatal'):
                append('Ошибка: '+str(data.get('error') or data.get('text')));status.set('Ошибка; подробности в журнале окна.')
            elif kind=='order': append('Приказ: '+str(data.get('product') or data.get('goal','действие')))
            elif kind=='discarded': append('Устаревший ответ модели отклонён; ожидается следующий.')
            elif kind=='status': status.set(data['text'])
            elif kind=='finished': status.set('Игра или посредник остановлены.')
        window.after(200,refresh)
    def close():
        controls.stopped.set();window.destroy()
    window.protocol('WM_DELETE_WINDOW',close);window.after(200,refresh);window.mainloop()

def main():
    parser=argparse.ArgumentParser();parser.add_argument('--game',required=True);parser.add_argument('--game-dir',required=True);parser.add_argument('--work-dir',required=True);parser.add_argument('--stage',choices=['observe','economy','full'],default='observe');parser.add_argument('--headless',action='store_true');parser.add_argument('--auto-start',action='store_true');parser.add_argument('--duration',type=int,default=0);parser.add_argument('--ui',action='store_true');args=parser.parse_args()
    if args.ui: run_window(args)
    else: run_agent(args)

if __name__=='__main__': main()
