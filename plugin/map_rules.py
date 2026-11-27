"""Independently authored region graphs, audited against public CS callout routes.

Coordinates are diagram positions, never world units. Edge seconds are explicit
simulation travel estimates, not measured navmesh distances. Missing minor routes,
boosts and jumps must not be interpreted as a complete CS2 navigation mesh.
"""
VERSION='regions-2026-11-15'

def make(name, nodes, edges, long, approach, flank, levels=None, note=''):
    # node: x,y,Chinese label; edge: start,end,seconds, optional type
    points={k:v[:2] for k,v in nodes.items()}
    links=[(r[0],r[1]) for r in edges]
    costs={'|'.join(sorted(r[:2])):r[2] for r in edges}
    special={'|'.join(sorted(r[:2])):r[3] for r in edges if len(r)>3}
    return {'nodes':points,'edges':links,'travel':costs,'edge_types':special,
            'labels':{k:v[2] for k,v in nodes.items()},'levels':levels or {},'long':long,
            'approach':approach,'flank':flank,'schema':2,'revision':VERSION,
            'label':'独立区域路线图 · '+name,'note':note,
            'source':'https://totalcsgo.com/callouts/'+('dust2' if name=='Dust2' else name.lower()),
            'limitations':'区域拓扑示意；非官方雷达或 navmesh，位置与通行时间未按游戏坐标标定。'}

MAPS={
 'Dust2':make('Dust2',{
  'T':[47,88,'T 出生区'],'CT':[57,23,'CT 出生区'],'mid':[47,53,'中路 / Xbox'],
  'outside':[78,82,'A 门外'],'Aentry':[84,55,'A 大道'],'A':[80,20,'A 包点'],
  'short':[65,40,'A 小道'],'Bentry':[18,63,'上层 B 洞'],'lower':[30,53,'下层 B 洞'],
  'B':[18,20,'B 包点'],'link':[39,25,'CT 中路'],'doors':[47,38,'中门'],'bdoors':[26,28,'B 门']},
  [('T','outside',5),('outside','Aentry',5),('Aentry','A',7),('T','mid',7),('mid','short',5),('short','A',5),
   ('T','Bentry',7),('Bentry','B',8),('Bentry','lower',3,'stairs'),('lower','mid',4),('mid','doors',3),
   ('doors','link',3),('link','bdoors',4),('bdoors','B',3),('link','CT',4),('CT','A',5)],
  ['mid','Aentry'],{'A':['Aentry','short'],'B':['Bentry','bdoors']},{'A':'short','B':'doors'},
  note='A 大与 A 小分开；下层 B 洞接中路，中门经 CT 中路到 B 门。'),
 'Mirage':make('Mirage',{
  'T':[84,85,'T 出生区'],'CT':[53,13,'CT 出生区'],'mid':[49,53,'中路'],
  'Aentry':[83,54,'A 坡'],'palace':[94,33,'宫殿'],'A':[78,23,'A 包点'],
  'Bentry':[18,65,'B 公寓'],'B':[17,23,'B 包点'],'underpass':[31,56,'下水道'],
  'short':[32,36,'B 小道'],'connector':[61,40,'拱门'],'window':[43,32,'VIP / 窗口房'],
  'link':[58,26,'丛林'],'market':[29,13,'超市']},
  [('T','Aentry',7),('Aentry','A',5),('T','palace',11),('palace','A',4),('T','mid',8),
   ('T','Bentry',12),('Bentry','B',6),('Bentry','underpass',5,'stairs'),('underpass','mid',3,'stairs'),
   ('mid','short',5),('short','B',5),('mid','connector',4),('connector','A',4),('connector','link',3),
   ('link','A',3),('link','window',3),('short','window',4,'ladder'),('CT','link',4),('CT','A',4),
   ('CT','market',6),('market','B',4)],
  ['mid','Aentry'],{'A':['Aentry','palace','connector'],'B':['Bentry','short']},{'A':'connector','B':'short'},
  note='宫殿、A 坡和拱门三路进 A；B 公寓、B 小道与超市分开。'),
 'Inferno':make('Inferno',{
  'T':[43,90,'T 出生区'],'CT':[44,12,'CT 出生区'],'mid':[51,60,'中路'],
  'second':[78,77,'侧道 / 二楼外'],'apps':[88,55,'A 二楼'],'Aentry':[71,40,'A 近点 / 短路'],
  'A':[82,20,'A 包点'],'arch':[51,34,'拱门 / 长路'],'link':[51,20,'书房 / 回防路'],
  'bottom':[35,74,'匪口 / 香蕉道口'],'Bentry':[19,51,'香蕉道'],'B':[18,20,'B 包点'],
  'construction':[26,11,'警家建筑区']},
  [('T','bottom',4),('bottom','mid',4),('bottom','Bentry',6),('Bentry','B',8),
   ('T','second',6),('second','apps',7),('second','mid',4),('apps','Aentry',4),('apps','A',5),
   ('mid','Aentry',5),('mid','arch',5),('Aentry','A',4),('arch','link',4),('link','A',4),
   ('arch','CT',5),('CT','link',3),('CT','construction',3),('construction','B',3),('CT','B',5)],
  ['mid','Bentry'],{'A':['Aentry','apps','arch'],'B':['Bentry','construction']},{'A':'arch','B':'arch'},
  note='香蕉道独立；转 B 必须回匪口或控制拱门、警家，不能从中路直接跳到 B。'),
 'Nuke':make('Nuke',{
  'T':[12,87,'T 出生区'],'CT':[48,12,'CT 出生区'],'mid':[20,56,'外场'],
  'Aentry':[43,68,'大厅'],'hut':[43,49,'铁板房 / Hut'],'squeaky':[56,56,'黄门'],
  'A':[46,30,'A 包点 · 上层'],'main':[27,32,'正门'],'garage':[12,23,'车库'],
  'radio':[65,70,'无线电 / 控制室'],'Bentry':[74,54,'坡道上层'],
  'link':[65,20,'地狱 / Heaven 通路'],'heaven':[57,33,'Heaven'],
  'secret':[12,72,'地下入口 / Secret'],'tunnels':[82,86,'地下通道'],
  'decon':[89,68,'消毒间'],'bottom_ramp':[78,37,'坡道下层'],'B':[89,22,'B 包点 · 地下'],
  'vents':[66,86,'通风管下层']},
  [('T','mid',5),('T','Aentry',6),('Aentry','hut',3),('hut','A',3),('Aentry','squeaky',3),('squeaky','A',3),
   ('Aentry','radio',4),('radio','Bentry',4),('Bentry','bottom_ramp',4,'stairs'),('bottom_ramp','B',4),
   ('mid','main',6),('main','A',3),('mid','garage',5),('garage','CT',6),('CT','link',3),
   ('link','heaven',3,'ladder'),('heaven','A',3,'ladder'),('link','Bentry',5),
   ('mid','secret',7),('secret','tunnels',5,'stairs'),('tunnels','decon',3),('decon','B',4),
   ('squeaky','vents',4,'vent'),('vents','tunnels',4)],
  ['mid','garage'],{'A':['hut','squeaky','main'],'B':['bottom_ramp','decon']},{'A':'main','B':'secret'},
  levels={'B':-1,'bottom_ramp':-1,'tunnels':-1,'decon':-1,'vents':-1,'heaven':1},
  note='上下层展开显示；跨层只经坡道、Secret 和通风管，不存在上层横穿直达 B。'),
 'Ancient':make('Ancient',{
  'T':[48,90,'T 出生区'],'CT':[48,11,'CT 出生区'],'mid':[46,55,'中路'],
  'Aentry':[17,55,'A 大厅 / 主道'],'A':[19,22,'A 包点'],'donut':[31,38,'甜甜圈 / Donut'],
  'temple':[29,12,'神庙'],'link':[47,29,'警家中路 / 红房'],'elbow':[36,75,'匪口连接'],
  'water':[70,82,'水道 / 遗迹'],'Bentry':[81,56,'B 坡'],'cave':[63,43,'洞穴 / 黑屋'],
  'lane':[77,30,'B 长短道'],'B':[81,17,'B 包点'],'back':[66,13,'B 后路']},
  [('T','elbow',4),('elbow','mid',5),('elbow','Aentry',6),('Aentry','A',7),('mid','donut',4),('donut','A',4),
   ('T','water',5),('water','Bentry',6),('water','mid',6),('mid','cave',5),('cave','B',5),
   ('Bentry','lane',5),('lane','B',4),('CT','back',4),('back','B',4),('CT','temple',4),('temple','A',4),
   ('CT','A',5),('CT','link',4),('link','mid',4)],
  ['mid','lane'],{'A':['Aentry','donut'],'B':['lane','cave']},{'A':'donut','B':'cave'},
  note='补全中路经甜甜圈打 A；B 坡和洞穴是不同入口。'),
 'Anubis':make('Anubis',{
  'T':[48,88,'T 出生区'],'CT':[46,10,'CT 出生区'],'mid':[48,42,'中路双门后'],
  'bridge':[48,62,'中桥 · 上层'],'water':[65,73,'运河 · 下层'],'boat':[80,58,'船区'],
  'Aentry':[82,41,'A 主道'],'A':[81,20,'A 包点'],'a_connector':[62,29,'A 连接'],
  'tunnel':[63,14,'A 天堂通道'],'ruins':[20,78,'遗迹'],'Bentry':[19,48,'B 长道 / 拱门'],
  'B':[18,22,'B 包点'],'palace':[33,39,'宫殿 / B 连接'],'street':[27,12,'B 警家街道'],
  'link':[44,25,'警家中路连接']},
  [('T','bridge',6),('bridge','mid',5),('T','water',5,'stairs'),('water','boat',4),('boat','Aentry',4),('Aentry','A',5),
   ('T','ruins',5),('ruins','Bentry',5),('Bentry','B',6),('ruins','bridge',6),
   ('water','palace',8),('palace','B',4),('mid','palace',4),('mid','a_connector',4),('a_connector','A',4),
   ('CT','link',4),('link','mid',3),('CT','street',4),('street','B',4),('CT','tunnel',4),('tunnel','A',4)],
  ['mid','Bentry'],{'A':['Aentry','a_connector'],'B':['Bentry','palace']},{'A':'a_connector','B':'palace'},
  levels={'water':-1,'boat':-1},
  note='中桥与下方水道是不同区域；水道走船区到 A，中路双门另接两侧连接。'),
 'Overpass':make('Overpass',{
  'T':[16,87,'T 出生区'],'CT':[32,13,'CT 出生区 · A 后方'],'A':[20,21,'A 包点 · 上层'],
  'mid':[27,63,'喷泉 / 派对'],'Aentry':[16,43,'厕所 / A 短道'],'long':[6,53,'A 大道'],
  'upper':[16,73,'匪家上层通道'],'connector':[47,62,'连接通道'],'water':[65,62,'工地 / 水域'],
  'tracks':[54,85,'铁路口'],'Bentry':[83,72,'怪兽口'],'short':[76,47,'B 短道'],
  'B':[83,25,'B 包点 · 下层'],'link':[49,28,'银行 / 回防楼梯'],
  'heaven':[68,21,'B 天堂'],'graffiti':[92,41,'涂鸦']},
  [('T','upper',4),('upper','mid',4),('mid','Aentry',5),('Aentry','A',6),('mid','long',5),('long','A',8),
   ('T','tracks',5),('tracks','Bentry',5),('Bentry','B',7),('tracks','water',6),('water','short',4),('short','B',4),
   ('upper','connector',4,'stairs'),('connector','mid',4,'stairs'),('connector','water',4),
   ('CT','A',2),('CT','link',3),('link','heaven',4),('heaven','graffiti',4,'stairs'),('graffiti','B',3)],
  ['long','Aentry'],{'A':['Aentry','long'],'B':['Bentry','short']},{'A':'Aentry','B':'connector'},
  levels={'connector':-1,'water':-1,'tracks':-1,'Bentry':-1,'short':-1,'B':-1,'graffiti':-1},
  note='CT 出生在 A 后方；A 公园/厕所与 B 怪兽/工地分层，经连接与警家楼梯转点。'),
}

def travel_time(graph,a,b):
    return graph['travel']['|'.join(sorted((a,b)))]
