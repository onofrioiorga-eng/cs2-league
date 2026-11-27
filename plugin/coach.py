"""Deterministic round planning from own resources and completed public outcomes.

This module cannot access opponent cash, commands, positions, or future RNG draws.
A decision is a game heuristic, not a professional team's actual playbook.
"""
import hashlib
import random

VERSION=1
T_NAMES={'default':'默认控图','execute':'爆弹进点','split':'中路夹击','fake':'假打转点','contact':'静步接触','rush':'快攻','push':'非常规前压','stack':'重防一侧','retake':'放点回防'}

def plan(view, seed):
    rng=random.Random(int.from_bytes(hashlib.sha256(f"{seed}|coach-v{VERSION}|{view['map']}|{view['round']}|{view['team']}".encode()).digest(),'big'))
    side=view['side'];own=view['own'];recent=view['recent'];round_no=view['round']
    cmd={'tactic':'default','site':'A','pace':'balanced','save':'normal','utility':'balanced','budget':'auto','loadout':'balanced'}
    cost=2900 if side=='CT' else 2700
    ready=sum(p['weapon'] in ('ak47','m4a4','awp') or p['money']>=cost+(650 if p.get('armor_hp',0)<50 else 0) for p in own)
    pistol=round_no in (1,13)
    late=round_no in (12,24) or round_no>24 and (round_no-24)%3==0
    matchpoint=view['enemy_score']>=12 and round_no<=24
    if pistol:budget='auto';money_reason='手枪局按位置购买'
    elif ready>=4:budget='full';money_reason=f'{ready}/5 人可持步枪或狙击枪，优先完整装备'
    elif late or matchpoint:budget='force';money_reason='半场末回合或对方赛点，投入现有资金'
    elif ready<=1:budget='eco';money_reason='主武器不足，节约一局恢复经济'
    else:budget='half';money_reason='装备不齐，半起并保留后续购买资金'
    cmd['budget']=budget
    # Use revealed bomb plants from completed rounds, never hidden attack commands.
    own_attacks=[r for r in recent if r['side']=='T' and r.get('site') in ('A','B')]
    recent_ct=[r['plant'] for r in recent if r['side']=='CT' and r.get('plant') in ('A','B')]
    side_reason='轮换进攻方向' if side=='T' else '均衡防守，保留支援'
    site=rng.choice(('A','B'))
    if side=='T' and own_attacks:
        last=own_attacks[-1];site=last['site'] if last['won'] and rng.random()<.65 else ('B' if last['site']=='A' else 'A')
        side_reason='保留上一轮奏效的进攻方向' if site==last['site'] else '调整上一轮的进攻方向'
    if side=='CT' and recent_ct and recent_ct.count(recent_ct[-1])>=2:
        site=recent_ct[-1];side_reason=f'对方近期多次在 {site} 安包，加强该侧'
    cmd['site']=site
    if side=='T':
        if budget=='eco':choices=['contact','rush','default'];weights=[4,2,2]
        elif pistol:choices=['rush','split','default'];weights=[3,2,3]
        else:
            choices=['default','execute','split','fake','contact','rush'];weights=[2,5,4,2,2,1]
            if view['map'] in ('Inferno','Nuke','Overpass'):weights=[3,6,2,2,2,1]
            entry=next((p for p in own if p['role']=='Entry'),None)
            if entry and entry['fire']>=80:weights[1]+=2;weights[5]+=1
    else:
        if budget=='eco':choices=['stack','push','default'];weights=[5,2,1]
        elif recent_ct and recent_ct.count(site)>=2:choices=['stack','default','retake'];weights=[4,4,1]
        else:choices=['default','retake','push'];weights=[7,2,1]
    last=view.get('last_tactic')
    if len(recent)>=2 and not recent[-1]['won'] and not recent[-2]['won'] and last in choices:
        weights[choices.index(last)]=.25
        side_reason+='；连败后降低原战术的使用概率'
    tactic=rng.choices(choices,weights=weights,k=1)[0];cmd['tactic']=tactic
    if tactic in ('execute','split','fake'):cmd.update(loadout='execute',utility='balanced')
    if tactic in ('rush','push'):cmd.update(pace='fast',utility='early',loadout='damage')
    if tactic=='contact':cmd.update(pace='slow',utility='late')
    if tactic=='retake':cmd.update(loadout='retake',utility='late')
    if tactic=='stack':cmd.update(loadout='damage',utility='balanced')
    if late or matchpoint:cmd['save']='never'
    elif budget=='eco':cmd['save']='early'
    reason=f"{side} · {T_NAMES[tactic]} {site}。{money_reason}；{side_reason}。"
    return cmd,reason
