"""CS2-style competitive economy rules; spatial damage remains a simulation."""
WEAPONS={
 'pistol':dict(price=0,damage=27,aim=-.07,reward=300,value=0,side='both'),
 'heavy':dict(price=700,damage=48,aim=-.13,reward=300,value=1,side='both'),
 'mac10':dict(price=1050,damage=28,aim=.025,reward=600,value=2,side='T'),
 'mp9':dict(price=1250,damage=29,aim=.03,reward=600,value=2,side='CT'),
 'ak47':dict(price=2700,damage=42,aim=.045,reward=300,value=3,side='T'),
 'm4a4':dict(price=2900,damage=39,aim=.06,reward=300,value=3,side='CT'),
 'awp':dict(price=4750,damage=115,aim=-.10,reward=100,value=4,side='both'),
}
GRENADES={'smoke':300,'flash':200,'he':300,'molotov':400,'incendiary':500,'decoy':50}
LOADOUTS=('balanced','execute','retake','damage')
BUYS=('auto','full','eco','force','half','anti')

def clear(p,money=None):
    p.update(weapon='pistol',armor=False,armor_hp=0,helmet=False,kit=False,grenades=[],utility=0)
    if money is not None:p['money']=money;p.pop('last_buy',None)

def can_carry(grenades,kind):
    if len(grenades)>=4:return False
    if kind=='flash':return grenades.count(kind)<2
    if kind in ('molotov','incendiary'):return not any(g in grenades for g in ('molotov','incendiary'))
    return kind not in grenades

def buy(p,policy,pistol_round,side='T',loadout='balanced',focused=False):
    before=p['money'];p.setdefault('grenades',[]);p.setdefault('kit',False);p.setdefault('helmet',False);p.setdefault('armor_hp',100 if p['armor'] else 0)
    budget=min(before,300) if policy=='eco' else max(0,before-2000) if policy=='half' else before
    if policy=='auto' and not pistol_round and before<3000 and p['weapon']=='pistol' and not focused:budget=min(before,300)
    buys=[]
    def spend(cost,item):
        nonlocal budget
        if cost>budget:return False
        budget-=cost;p['money']-=cost;buys.append({'item':item,'cost':cost});return True
    rifle='m4a4' if side=='CT' else 'ak47';smg='mp9' if side=='CT' else 'mac10'
    if not pistol_round and policy!='eco':
        choices=['awp',rifle,smg,'heavy'] if p['role']=='AWPer' else [rifle,smg,'heavy']
        if policy=='anti' and p['role']!='AWPer':choices=[smg,rifle,'heavy']
        for w in choices:
            reserve=650 if not p['armor'] else 0
            if WEAPONS[w]['value']>WEAPONS[p['weapon']]['value'] and WEAPONS[w]['price']+reserve<=budget:
                spend(WEAPONS[w]['price'],w);p['weapon']=w;break
    if not (pistol_round and p['role']=='Support') and p['armor_hp']<50 and spend(650,'kevlar'):p['armor']=True;p['armor_hp']=100
    if not pistol_round and p['armor'] and not p['helmet'] and spend(350,'helmet'):p['helmet']=True
    if side=='CT' and not p['kit'] and policy!='eco' and p['role'] in ('Support','IGL') and spend(400,'kit'):p['kit']=True
    fire='incendiary' if side=='CT' else 'molotov'
    wants={'balanced':['smoke','flash',fire,'he'],'execute':['smoke','flash','flash',fire],
           'retake':['smoke','flash',fire,'flash'],'damage':['he',fire,'flash','smoke']}[loadout]
    if pistol_round and p['role']=='Support':wants=['smoke','flash','he','flash'] if side=='CT' else ['flash','smoke','he','flash']
    for g in wants:
        # Desired multiplicity, rather than repeatedly buying a second flash every round.
        if g!='flash' and g in p['grenades']:continue
        if g=='flash' and p['grenades'].count(g)>=wants.count(g):continue
        if can_carry(p['grenades'],g) and spend(GRENADES[g],g):p['grenades'].append(g)
    p['utility']=len(p['grenades']);p['last_buy']=buys
    return before-p['money']

def team_drops(squad,policy,side):
    """A rich teammate can buy one rifle for a poor pistol holder; no minted cash."""
    if policy not in ('auto','full','force'):return []
    rifle='m4a4' if side=='CT' else 'ak47';cost=WEAPONS[rifle]['price'];out=[]
    for i,p in enumerate(squad):
        if p['weapon']!='pistol':continue
        donors=sorted([(j,q) for j,q in enumerate(squad) if j!=i and q['money']>=cost+(1000 if policy=='force' else 2000) and WEAPONS[q['weapon']]['value']>=3],key=lambda v:-v[1]['money'])
        if donors:
            j,donor=donors[0];donor['money']-=cost;p['weapon']=rifle;out.append({'from':j,'to':i,'weapon':rifle,'spent':cost})
    return out
