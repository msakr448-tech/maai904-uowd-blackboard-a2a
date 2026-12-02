from pathlib import Path
from PIL import Image,ImageDraw,ImageFont
out=Path(__file__).with_name('governance.png')
W,H=1560,900
im=Image.new('RGB',(W,H),'#f8fafc');d=ImageDraw.Draw(im)
font='/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf';bold='/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf'
F=lambda z,b=False:ImageFont.truetype(bold if b else font,z)
NAVY='#143553';BLUE='#386C93';TEXT='#19344A';MUTED='#637789'
d.rounded_rectangle((28,25,W-28,115),15,fill=NAVY)
d.text((53,43),'UOWD SMARTASSIST  |  HUMAN REVIEW AND KNOWLEDGE IMPROVEMENT',font=F(29,True),fill='white')
d.text((53,86),'MAAI904 academic prototype  •  No n8n, production UOWD accounts or real helpdesk integration',font=F(17),fill='#dce9f4')

def box(x,y,w,h,title,lines,col):
 d.rounded_rectangle((x,y,x+w,y+h),18,fill=col,outline='#B5C6D7',width=2)
 d.text((x+18,y+17),title,font=F(19,True),fill=TEXT)
 for i,s in enumerate(lines):d.text((x+18,y+54+24*i),s,font=F(16),fill=TEXT)

def arrow(x1,y1,x2,y2):
 d.line((x1,y1,x2,y2),fill=BLUE,width=4)
 import math
 a=math.atan2(y2-y1,x2-x1);L=14;side=6
 l=(x2-int(L*math.cos(a)+side*math.sin(a)),y2-int(L*math.sin(a)-side*math.cos(a)))
 r=(x2-int(L*math.cos(a)-side*math.sin(a)),y2-int(L*math.sin(a)+side*math.cos(a)))
 d.polygon([(x2,y2),l,r],fill=BLUE)

d.text((50,147),'FLOW 1  •  HUMAN-IN-THE-LOOP CASE DECISION',font=F(22,True),fill=NAVY)
xs=[40,346,652,958,1264];y=185;w=256;h=150
nodes=[('Support case',['Student, staff','or visitor'],'#eaf2fb'),
('Risk Review Agent',['A2A assessment','Urgency & sensitivity'],'#fff0d9'),
('Private AI draft',['Approved sources','Never sent as-is'],'#eeeafd'),
('Staff decision',['Approve / edit','Reject / more info'],'#eaf2fb'),
('Approved answer',['Shown inside','chat or case'],'#e3f5e9')]
for x,(title,lines,col) in zip(xs,nodes):box(x,y,w,h,title,lines,col)
for x in xs[:-1]:arrow(x+w+3,y+75,xs[xs.index(x)+1]-7,y+75)
d.text((54,356),'Evidence and the review decision are recorded in the case and governance audit log.',font=F(18),fill=MUTED)
d.line((50,414,1510,414),fill='#d0dce6',width=2)
d.text((50,452),'FLOW 2  •  KNOWLEDGE IMPROVEMENT WITH TWO-PERSON APPROVAL',font=F(22,True),fill=NAVY)
y=490
nodes=[('Resolved case',['Policy clarification','from staff'],'#eaf2fb'),
('FAQ proposal',['Remove personal data','Set audience'],'#fff0d9'),
('Independent review',['Different authorised','staff or admin'],'#eeeafd'),
('Approved KB',['Verified entry','with provenance'],'#e3f5e9'),
('Direct FAQ path',['Next matching','question answered'],'#e3f5e9')]
for x,(title,lines,col) in zip(xs,nodes):box(x,y,w,h,title,lines,col)
for x in xs[:-1]:arrow(x+w+3,y+75,xs[xs.index(x)+1]-7,y+75)
d.text((54,670),'A proposal is NOT published until an independent authorised reviewer approves it.',font=F(18),fill=MUTED)
d.rounded_rectangle((50,748,1510,852),14,fill='#e8eff6')
d.text((75,767),'BLACKBOARD + A2A:  Agent findings, task retries and risk assessments remain traceable.',font=F(20,True),fill=NAVY)
d.text((75,801),'Controls: role-based access • versioned evidence • source checks • approval audit • internal support queue',font=F(18),fill=TEXT)
im.save(out)
print(out,im.size)
