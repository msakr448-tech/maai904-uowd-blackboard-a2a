'use strict';
/* Face sign-in, face enrolment, biometrics administration and the document-verification dashboard. */
const $=s=>document.querySelector(s), main=$('#main'), page=document.body.dataset.page;
const e=v=>String(v??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const enc=encodeURIComponent, pct=v=>v==null?'-':Math.round(v*100)+'%', dt=t=>t?new Date(t*1000).toLocaleString():'-';
const lab=v=>String(v||'').replace(/_/g,' ');
let user=null;
async function api(path,data,method){const r=await fetch(path,{method:method||(data===undefined?'GET':'POST'),credentials:'same-origin',headers:data===undefined?{}:{'Content-Type':'application/json'},...(data===undefined?{}:{body:JSON.stringify(data)})});let j;try{j=await r.json()}catch{throw Error('The server returned an unexpected response.')}if(!r.ok&&j.ok!==false&&r.status!==423)throw Error(j.error||'Request failed');if(j.ok===false&&j.error)throw Error(j.error);return j}
const sleep=ms=>new Promise(r=>setTimeout(r,ms));
const fileToDataURL=f=>new Promise((res,rej)=>{const r=new FileReader();r.onload=()=>res(r.result);r.onerror=rej;r.readAsDataURL(f)});

function header(){const pages=[['chat','Support']];if(user){pages.push(['verify','Verification']);if(user.role==='student')pages.push(['face','Face sign-in'])}
 if(user&&['staff','admin'].includes(user.role))pages.push(['staff','Staff desk'],['docverify','Document verification'],['console','Blackboard console']);
 if(user?.role==='admin')pages.push(['biometrics','Biometrics admin']);
 $('#nav').innerHTML=pages.map(([id,t])=>`<a href="/${id}.html" class="${page===id?'active':''}">${t}</a>`).join('');
 $('#identity').textContent=user?`${user.full_name} · ${lab(user.role)}`:'';$('#logout').classList.toggle('hidden',!user);
 $('#logout').onclick=async()=>{await api('/api/auth/logout',{});location.href='/login.html'}}

/* ------------------------------------------------------------------ camera */
const cam={stream:null,video:null};
async function startCamera(box){stopCamera();box.innerHTML='<video autoplay playsinline muted></video><div class="oval"></div><div class="prompt" id="prompt">Starting camera…</div>';cam.video=box.querySelector('video');
 try{cam.stream=await navigator.mediaDevices.getUserMedia({video:{width:{ideal:960},height:{ideal:720},facingMode:'user'},audio:false})}catch(x){throw Error('The camera could not be opened. Allow camera access in the browser, or use password sign-in.')}
 cam.video.srcObject=cam.stream;await new Promise(r=>cam.video.onloadedmetadata=r);await cam.video.play();say('Look straight at the camera')}
function stopCamera(){if(cam.stream)cam.stream.getTracks().forEach(t=>t.stop());cam.stream=null}
function say(t){const p=$('#prompt');if(p)p.textContent=t}
function grab(){const v=cam.video,c=document.createElement('canvas');c.width=v.videoWidth;c.height=v.videoHeight;c.getContext('2d').drawImage(v,0,0);return c.toDataURL('image/jpeg',0.9)}
function progress(state){const el=$('#steps');if(!el)return;const names=[['center','Look straight'],['left','Turn left'],['right','Turn right']];el.innerHTML=names.map(([k,t])=>`<span class="${state[k]||''}">${t}</span>`).join('')}
async function livenessCapture(){const frames={center:[],left:[],right:[]},st={};
 for(const [k,t] of [['center','Look straight at the camera'],['left','Slowly turn your head to the LEFT'],['right','Now turn your head to the RIGHT']]){st[k]='now';progress(st);say(t);await sleep(k==='center'?900:1700);frames[k].push(grab());await sleep(250);frames[k].push(grab());st[k]='done';progress(st)}
 say('Checking…');return frames}

/* ------------------------------------------------------------------ face sign-in */
async function faceLogin(){const eng=await api('/api/biometric/engine');
 main.innerHTML=`<div class="login"><div class="panel pad" style="max-width:640px"><div class="kicker">Biometric sign-in</div><h1>Sign in with your face</h1>
 <p class="muted">Enter your student ID, then follow the prompts. We check that you are a live person (head-turn challenge) and compare your face with the template you enrolled. Nothing is stored from this attempt except a log entry.</p>
 ${eng.login_available?'':`<p class="notice">Face sign-in is not available on this server: ${e(eng.hint||'it is switched off')}. Use your password.</p>`}
 <form id="ff"><label for="fu">Student ID</label><input id="fu" required autocomplete="username" placeholder="e.g. 1122334"><div id="err" class="error hidden" role="alert"></div>
 <button class="primary full" ${eng.login_available?'':'disabled'}>Start camera</button></form>
 <div id="camwrap" class="hidden"><div class="cam" id="cam"></div><div class="steps3" id="steps"></div></div><div id="res"></div>
 <p class="small muted" style="margin-top:14px">Engine: ${e(eng.engine)} · match threshold ${e(eng.threshold)} · ${e(eng.liveness)}</p>
 <div class="or">or</div><a class="link" href="/login.html">Sign in with username and password</a></div></div>`;
 $('#ff').onsubmit=async ev=>{ev.preventDefault();const u=$('#fu').value.trim(),err=$('#err');err.classList.add('hidden');$('#res').innerHTML='';
  try{$('#camwrap').classList.remove('hidden');await startCamera($('#cam'));progress({});const frames=await livenessCapture();stopCamera();
   const r=await api('/api/biometric/login',{username:u,frames});
   if(r.ok){$('#cam').innerHTML='<div class="prompt">Signed in</div>';$('#res').innerHTML=`<p class="success">Welcome, ${e(r.user.full_name)}. Match score ${e(r.score)} (threshold ${e(r.threshold)}).</p>`;setTimeout(()=>location.href='/chat.html',900);return}
   $('#camwrap').classList.add('hidden');
   $('#res').innerHTML=`<div class="notice"><b>Not signed in.</b> ${e(r.reason||'')}${r.score!=null?`<br>Match score ${e(r.score)} (needs ${e(r.threshold)}).`:''}${r.attempts_left!=null&&!r.locked?`<br>${e(r.attempts_left)} attempt(s) left before a temporary lock.`:''}</div>
   ${r.liveness?.checks?`<details><summary>Liveness details</summary><ul>${Object.entries(r.liveness.checks).map(([k,v])=>`<li>${e(lab(k))}: <b class="${v?'okc':'badc'}">${v?'passed':'failed'}</b></li>`).join('')}</ul></details>`:''}
   <div class="actions">${r.locked?'':'<button class="primary" id="retry">Try again</button>'}<a class="link" href="/login.html">Use password instead</a></div>`;
   const rb=$('#retry');if(rb)rb.onclick=()=>$('#ff').requestSubmit()}
  catch(x){stopCamera();$('#camwrap').classList.add('hidden');err.textContent=x.message;err.classList.remove('hidden')}}}

/* ------------------------------------------------------------------ enrolment (student) */
async function faceEnrol(){if(!user){location.href='/login.html';return}
 const s=await api('/api/biometric/me');
 main.innerHTML=`<div class="kicker">Biometric sign-in</div><h1>Face sign-in</h1><p class="muted">Optional. Password sign-in always stays available.</p>
 <div class="grid2" style="margin-top:16px"><section class="panel pad"><h2>Status</h2>
 ${s.enrolled?`<p><span class="lbl ok">Enrolled</span></p><dl class="kv"><dt>Enrolled</dt><dd>${dt(s.template.created_at)}</dd><dt>Last updated</dt><dd>${dt(s.template.updated_at)}</dd><dt>Photos used</dt><dd>${e(s.template.samples)}</dd><dt>Engine</dt><dd>${e(s.template.engine)}</dd><dt>Deleted automatically</dt><dd>${dt(s.template.expires_at)}</dd></dl>
 <div class="actions"><button id="del">Withdraw consent and delete my template</button></div>`:'<p><span class="lbl warnl">Not enrolled</span></p><p class="muted">Enrol to sign in with your face instead of a password.</p>'}
 <p class="small muted">Engine: ${e(s.engine)}${s.production_models?'':' (demo engine - an administrator must install the face models for real sign-in)'}</p></section>
 <section class="panel pad"><h2>${s.enrolled?'Update my template':'Enrol my face'}</h2>
 <div class="consent">${e(s.consent_text)}<label class="check"><input type="checkbox" id="consent"> I have read this and give my explicit consent.</label></div>
 <div class="tabs" style="margin-top:12px"><button id="tcam" class="active">Use camera</button><button id="tfile">Upload photos</button></div>
 <div id="capture"><div class="cam" id="cam"><div class="prompt">Camera off</div></div><div class="actions"><button id="startc">Start camera</button><button id="snap" disabled>Take photo</button></div></div>
 <div id="upload" class="hidden"><label>1 to 5 clear, front-facing photos (JPG/PNG)</label><input type="file" id="files" accept="image/jpeg,image/png" multiple></div>
 <div class="thumbs" id="thumbs"></div><div id="err" class="error hidden" role="alert"></div><div id="res"></div>
 <button class="primary" id="enrol">Create template</button><p class="small muted">Tip: even light on your face, no hat or sunglasses, only you in the picture. Three photos give the best results.</p></section></div>`;
 const shots=[];const draw=()=>$('#thumbs').innerHTML=shots.map(s=>`<img src="${s}" alt="captured photo">`).join('');
 $('#tcam').onclick=()=>{$('#tcam').classList.add('active');$('#tfile').classList.remove('active');$('#capture').classList.remove('hidden');$('#upload').classList.add('hidden')};
 $('#tfile').onclick=()=>{stopCamera();$('#tfile').classList.add('active');$('#tcam').classList.remove('active');$('#upload').classList.remove('hidden');$('#capture').classList.add('hidden')};
 $('#startc').onclick=async()=>{try{await startCamera($('#cam'));$('#snap').disabled=false}catch(x){showErr(x.message)}};
 $('#snap').onclick=()=>{if(shots.length>=5)shots.shift();shots.push(grab());draw();say(`${shots.length} photo(s) taken`)};
 $('#files').onchange=async ev=>{shots.length=0;for(const f of [...ev.target.files].slice(0,5))shots.push(await fileToDataURL(f));draw()};
 $('#enrol').onclick=async()=>{showErr('');if(!$('#consent').checked){showErr('Tick the consent box first.');return}if(!shots.length){showErr('Take or upload at least one photo.');return}
  const b=$('#enrol');b.disabled=true;b.textContent='Checking photos…';
  try{const r=await api('/api/biometric/enrol',{images:shots,consent:true});stopCamera();$('#res').innerHTML=`<p class="success">Template created from ${r.samples_used} photo(s). You can now sign in with your face.</p>${qualityTable(r.quality)}`;setTimeout(faceEnrol,2500)}
  catch(x){showErr(x.message)}finally{b.disabled=false;b.textContent='Create template'}};
 const d=$('#del');if(d)d.onclick=async()=>{if(!confirm('Delete your face template? You can enrol again later.'))return;await api('/api/biometric/me',undefined,'DELETE');faceEnrol()}}
function showErr(m){const x=$('#err');if(!x)return;x.textContent=m;x.classList.toggle('hidden',!m)}
function qualityTable(q){return `<table class="data"><tr><th>Photo</th><th>Result</th><th>Sharpness</th><th>Brightness</th><th>Face size</th></tr>${(q||[]).map(r=>`<tr><td>${r.image}</td><td class="${r.ok?'okc':'badc'}">${r.ok?'usable':e(r.reason)}</td><td>${e(r.metrics?.sharpness??'-')}</td><td>${e(r.metrics?.brightness??'-')}</td><td>${e(r.metrics?.face_px??'-')} px</td></tr>`).join('')}</table>`}

/* ------------------------------------------------------------------ biometrics administration */
async function bioAdmin(){if(user?.role!=='admin'){location.href='/login.html';return}
 const [s,st,lg]=await Promise.all([api('/api/biometric/admin/summary'),api('/api/biometric/admin/students'),api('/api/biometric/admin/logs?limit=100')]);
 const l7=s.last_7_days||{};const days=[...new Set(s.daily.map(d=>d.d))];const mx=Math.max(1,...days.map(d=>s.daily.filter(x=>x.d===d).reduce((a,x)=>a+x.ok+x.fail,0)));
 main.innerHTML=`<div class="kicker">Administration</div><h1>Biometric sign-in</h1><p class="muted">Enrolled students, sign-in activity and lockouts. Engine: <b>${e(s.engine)}</b>${s.production_models?'':' - demo engine; run <code>python scripts/download_models.py</code> for real sign-in'} · threshold ${e(s.threshold)} · lock after ${e(s.settings.max_failures)} failures for ${e(s.settings.lockout_minutes)} min · templates kept ${e(s.settings.retention_days)} days.</p>
 <div class="cards4"><div class="stat"><b>${s.enrolled}/${s.students}</b><small>students enrolled (${pct(s.enrolment_rate)})</small></div><div class="stat"><b>${l7.face_ok||0}</b><small>face sign-ins, 7 days</small></div><div class="stat"><b>${l7.face_fail||0}</b><small>failed face attempts, 7 days</small></div><div class="stat"><b>${l7.password_ok||0}</b><small>password sign-ins, 7 days</small></div><div class="stat"><b>${s.locked_accounts.length}</b><small>accounts locked now</small></div></div>
 <section class="panel pad"><h2>Sign-ins per day (successful and failed, both methods)</h2><div class="bars">${days.map(d=>{const r=s.daily.filter(x=>x.d===d);const ok=r.reduce((a,x)=>a+x.ok,0),f=r.reduce((a,x)=>a+x.fail,0);return `<div title="${d}: ${ok} ok, ${f} failed"><i class="a" style="height:${ok/mx*100}px"></i><i class="f" style="height:${f/mx*100}px"></i></div>`}).join('')||'<p class="muted">No sign-ins yet.</p>'}</div><div class="legend"><span><i class="a"></i>successful</span><span><i class="f"></i>failed</span></div></section>
 <section class="panel pad" style="margin-top:16px"><div class="between"><h2>Students</h2><input id="flt" placeholder="Filter by name or ID" style="max-width:240px"></div><div class="tablewrap"><table class="data" id="stu"></table></div></section>
 <section class="panel pad" style="margin-top:16px"><h2>Create a student account</h2><p class="muted small">For testers and new students. Use synthetic details or ones the person agreed to share. The student can then sign in with the password and enrol their face.</p><div class="formrow"><label for="nsn">Student ID</label><input id="nsn" inputmode="numeric" placeholder="1122336"><label for="nname">Full name</label><input id="nname" placeholder="Test Student"><label for="nprog">Programme</label><input id="nprog" placeholder="Master of Applied Artificial Intelligence"><label for="npw">Temporary password (8+ characters)</label><input id="npw" type="password" autocomplete="new-password"></div><div id="nerr" class="error hidden" role="alert"></div><div id="nres"></div><button class="primary" id="ncreate">Create account</button></section>
 <section class="panel pad" style="margin-top:16px"><h2>Enrol a student at the desk</h2><p class="muted small">For students who come in person. Confirm that the student signed the consent form.</p><div class="formrow"><label>Student ID</label><input id="aun" placeholder="1122334"><label>Photos (1-5)</label><input type="file" id="afiles" accept="image/jpeg,image/png" multiple><label class="check"><input type="checkbox" id="acons"> The student gave explicit written consent</label></div><div id="err" class="error hidden"></div><div id="ares"></div><button class="primary" id="aenrol">Enrol</button></section>
 <section class="panel pad" style="margin-top:16px"><div class="between"><h2>Authentication log</h2><select id="lm"><option value="">All methods</option><option value="face">Face</option><option value="password">Password</option><option value="admin_unlock">Unlocks</option></select></div><div class="tablewrap"><table class="data" id="logt"></table></div></section>`;
 const drawStu=()=>{const f=$('#flt').value.toLowerCase();$('#stu').innerHTML=`<tr><th>Student</th><th>ID</th><th>Face template</th><th>Last sign-in</th><th>State</th><th></th></tr>`+st.students.filter(r=>!f||(r.full_name+r.username).toLowerCase().includes(f)).map(r=>`<tr><td>${e(r.full_name)}<br><small class="muted">${e(r.program||'')}</small></td><td>${e(r.username)}</td><td>${r.enrolled?`<span class="lbl ok">enrolled</span><br><small class="muted">${dt(r.updated_at)} · ${e(r.engine)}</small>`:'<span class="lbl warnl">not enrolled</span>'}</td><td>${r.last_sign_in?`${dt(r.last_sign_in.ts)}<br><small class="muted">${e(r.last_sign_in.method)} · ${r.last_sign_in.success?'ok':'failed'}</small>`:'-'}</td><td>${r.locked?'<span class="lbl bad">locked</span>':'active'}</td><td>${r.locked?`<button class="minibtn" data-unlock="${e(r.username)}">Unlock</button>`:''}${r.enrolled?`<button class="minibtn" data-del="${e(r.username)}">Delete template</button>`:''}</td></tr>`).join('');
  document.querySelectorAll('[data-del]').forEach(b=>b.onclick=async()=>{if(!confirm(`Delete the face template of ${b.dataset.del}?`))return;await api('/api/biometric/admin/students/'+enc(b.dataset.del),undefined,'DELETE');bioAdmin()});
  document.querySelectorAll('[data-unlock]').forEach(b=>b.onclick=async()=>{await api(`/api/biometric/admin/students/${enc(b.dataset.unlock)}/unlock`,{});bioAdmin()})};
 const drawLog=rows=>$('#logt').innerHTML=`<tr><th>Time</th><th>User</th><th>Method</th><th>Result</th><th>Score</th><th>Liveness</th><th>Reason</th><th>IP</th></tr>`+rows.map(r=>`<tr><td>${dt(r.ts)}</td><td>${e(r.username)}</td><td>${e(lab(r.method))}</td><td class="${r.success?'okc':'badc'}">${r.success?'success':'failed'}</td><td>${r.score==null?'-':(+r.score).toFixed(3)}</td><td>${r.liveness==null?'-':r.liveness?'passed':'failed'}</td><td>${e(r.reason)}</td><td>${e(r.ip)}</td></tr>`).join('');
 drawStu();drawLog(lg.logs);$('#flt').oninput=drawStu;
 $('#lm').onchange=async()=>drawLog((await api('/api/biometric/admin/logs?limit=200&method='+enc($('#lm').value))).logs);
 $('#ncreate').onclick=async()=>{const ne=$('#nerr');ne.classList.add('hidden');try{const r=await api('/api/biometric/admin/students',{student_no:$('#nsn').value.trim(),full_name:$('#nname').value,program:$('#nprog').value,password:$('#npw').value});$('#nres').innerHTML=`<p class="success">Account ${e(r.student.username)} created for ${e(r.student.full_name)}. They can sign in with the password now, then enrol their face on the Face sign-in page.</p>`;$('#aun').value=r.student.username;$('#npw').value='';setTimeout(bioAdmin,2500)}catch(x){ne.textContent=x.message;ne.classList.remove('hidden')}};
 $('#aenrol').onclick=async()=>{showErr('');try{const imgs=[];for(const f of [...$('#afiles').files].slice(0,5))imgs.push(await fileToDataURL(f));if(!imgs.length)throw Error('Choose at least one photo.');const r=await api('/api/biometric/admin/enrol',{username:$('#aun').value.trim(),images:imgs,consent_confirmed:$('#acons').checked});$('#ares').innerHTML=`<p class="success">Enrolled from ${r.samples_used} photo(s).</p>${qualityTable(r.quality)}`;setTimeout(bioAdmin,2000)}catch(x){showErr(x.message)}}}

/* ------------------------------------------------------------------ document verification dashboard */
let dvSel=null, dvFilter={status:'',label:'',q:''};
async function docDash(){if(!user||!['staff','admin'].includes(user.role)){location.href='/login.html';return}
 main.innerHTML=`<div class="kicker">Registry · staff tools</div><h1>Document verification</h1><p class="muted">Upload a degree or certificate. The AI pipeline reads it, checks it against the Registry's signed records and looks for signs of editing. It supports your decision - it does not replace official verification.</p>
 <div class="cards4" id="cards"></div><div id="chart"></div>
 <div class="grid2" style="margin-top:16px"><section class="panel pad"><h2>New verification</h2><form id="up"><label>Document (PDF, JPG or PNG, up to 10 MB)</label><input type="file" id="file" accept="application/pdf,image/jpeg,image/png">
 <label>Student name</label><input id="m_student_name"><label>University</label><input id="m_university" value="University of Wollongong in Dubai"><label>Degree title</label><input id="m_degree_title"><label>Graduation date</label><input id="m_graduation_date" placeholder="15 November 2024"><label>Certificate / reference number</label><input id="m_reference_number" placeholder="UOWD-2024-XXXXXX">
 <div id="err" class="error hidden" role="alert"></div><button class="primary full" id="go">Verify document</button></form>
 <p class="small muted" style="margin-top:10px">Try a SPECIMEN document:</p><div class="chips" id="samples"></div></section>
 <section class="panel pad"><div class="between"><h2>Submissions</h2><input id="q" placeholder="Search" style="max-width:200px"></div><div class="chips" id="filters"></div><div class="tablewrap"><table class="data" id="list"></table></div></section></div>
 <section class="panel pad hidden" id="detail" style="margin-top:16px"></section>`;
 $('#up').onsubmit=async ev=>{ev.preventDefault();const f=$('#file').files[0];if(!f){showErr('Choose a PDF, JPG or PNG file first.');return}submitDoc(await fileToDataURL(f),f.name)};
 $('#q').oninput=()=>{dvFilter.q=$('#q').value;loadList()};
 api('/api/documents/samples').then(r=>{const nice={'1_genuine_certificate.jpg':'Genuine','2_edited_award.jpg':'Edited award','3_copy_move_seal.jpg':'Copied seal','4_fake_template.jpg':'Fake template'};$('#samples').innerHTML=(r.samples||[]).map(s=>`<button data-s="${e(s)}">${e(nice[s]||s)}</button>`).join('')||'<span class="muted small">No samples on this server.</span>';
  document.querySelectorAll('#samples button').forEach(b=>b.onclick=async()=>{const blob=await (await fetch('/api/documents/samples/'+enc(b.dataset.s))).blob();
   ['student_name','degree_title','graduation_date','reference_number'].forEach(k=>$('#m_'+k).value=({student_name:'Aisha Rahman',degree_title:'Bachelor of Computer Science',graduation_date:'15 November 2024',reference_number:'UOWD-2024-AR7K2Q'})[k]);
   submitDoc(await fileToDataURL(blob),b.dataset.s)})}).catch(()=>{});
 await Promise.all([loadAnalytics(),loadList()])}
async function submitDoc(data,name){showErr('');const b=$('#go');b.disabled=true;b.textContent='Analysing… (OCR, Registry check, forensics)';
 const metadata={};['student_name','university','degree_title','graduation_date','reference_number'].forEach(k=>metadata[k]=$('#m_'+k).value.trim());
 try{const r=await api('/api/verification/submissions',{file:data,filename:name,metadata});dvSel=r.id;await Promise.all([loadAnalytics(),loadList()]);showDetail(r)}catch(x){showErr(x.message)}finally{b.disabled=false;b.textContent='Verify document'}}
async function loadAnalytics(){const a=await api('/api/verification/analytics');
 $('#cards').innerHTML=`<div class="stat"><b>${a.total}</b><small>documents submitted</small></div><div class="stat"><b>${a.likely_authentic}</b><small>likely authentic</small></div><div class="stat"><b>${a.flagged}</b><small>potentially fraudulent</small></div><div class="stat"><b>${a.inconclusive}</b><small>inconclusive</small></div><div class="stat"><b>${a.pending_review}</b><small>awaiting review or escalated</small></div>`;
 const mx=Math.max(1,...a.daily.map(d=>d.n));$('#chart').innerHTML=a.daily.length?`<section class="panel pad"><h2>Submissions, last 30 days</h2><div class="bars">${a.daily.map(d=>`<div title="${d.d}: ${d.n}"><i class="a" style="height:${d.authentic/mx*100}px"></i><i class="n" style="height:${d.inconclusive/mx*100}px"></i><i class="f" style="height:${d.flagged/mx*100}px"></i></div>`).join('')}</div><div class="legend"><span><i class="a"></i>likely authentic</span><span><i class="n"></i>inconclusive</span><span><i class="f"></i>potentially fraudulent</span></div></section>`:''}
async function loadList(){const qs=`status=${enc(dvFilter.status)}&label=${enc(dvFilter.label)}&q=${enc(dvFilter.q)}`;const r=await api('/api/verification/submissions?'+qs);
 const F=[['','All'],['status:awaiting_review','Awaiting review'],['status:escalated','Escalated'],['label:potentially_fraudulent','Flagged'],['label:inconclusive','Inconclusive'],['label:likely_authentic','Likely authentic'],['status:approved','Approved'],['status:rejected','Rejected']];
 const cur=dvFilter.status?'status:'+dvFilter.status:dvFilter.label?'label:'+dvFilter.label:'';
 $('#filters').innerHTML=F.map(([k,t])=>`<button data-f="${k}" class="${cur===k?'active':''}">${t}</button>`).join('');
 document.querySelectorAll('#filters button').forEach(b=>b.onclick=()=>{const [k,v]=(b.dataset.f||':').split(':');dvFilter.status=k==='status'?v:'';dvFilter.label=k==='label'?v:'';loadList()});
 $('#list').innerHTML=`<tr><th>Submission</th><th>Result</th><th>Status</th></tr>`+(r.submissions.map(s=>`<tr class="click ${s.id===dvSel?'sel':''}" data-id="${e(s.id)}"><td><b>${e(s.id)}</b><br><small class="muted">${e(s.metadata.student_name||s.filename)} · ${dt(s.created_at)}</small></td><td><span class="lbl ${e(s.label)}">${e(s.label_text)}</span><br><small class="muted">${pct(s.confidence)} confidence</small></td><td>${e(lab(s.status))}</td></tr>`).join('')||'<tr><td colspan="3" class="muted">No submissions yet.</td></tr>');
 document.querySelectorAll('#list tr[data-id]').forEach(tr=>tr.onclick=async()=>{dvSel=tr.dataset.id;showDetail(await api('/api/verification/submissions/'+enc(dvSel)));loadList()})}
function showDetail(s){const r=s.result,d=$('#detail');d.classList.remove('hidden');const ex=r.extracted||{},el=r.elements||{},fz=r.forensics||{},pl=r.pipeline||{};
 d.innerHTML=`<div class="between"><div><div class="kicker">${e(s.id)} · ${e(s.filename)}</div><h2>Verification result</h2></div><a class="link" href="/api/verification/submissions/${enc(s.id)}/report.pdf">Download PDF report</a></div>
 <div class="verdictbox ${e(s.label)}"><b>${e(s.label_text)}</b> · ${pct(s.confidence)} confidence<div class="meter"><i style="width:${Math.round(s.confidence*100)}%"></i></div></div>
 <p class="small muted">${e(r.disclaimer)}</p>
 <div class="grid2"><div><h3>Why</h3><ul>${(r.explanation||[]).map(x=>`<li>${e(x)}</li>`).join('')}</ul><h3>Recommended next steps</h3><ol>${(r.next_steps||[]).map(x=>`<li>${e(x)}</li>`).join('')}</ol>
 <h3>Review decision</h3><p>Status: <b>${e(lab(s.status))}</b>${s.decided_at?` · ${dt(s.decided_at)}`:''}</p><label>Note (required when rejecting, or approving a flagged document)</label><textarea id="note" rows="2"></textarea><div class="actions"><button class="primary" data-a="approve">Approve</button><button data-a="reject">Reject</button><button data-a="escalate">Escalate to Registry</button></div><div id="derr" class="error hidden"></div>
 <h3>Extracted information</h3><dl class="kv"><dt>Holder name</dt><dd>${e(ex.holder_name||'-')}</dd><dt>Award</dt><dd>${e(ex.award||'-')}</dd><dt>Student number</dt><dd>${e(ex.student_number||'-')}</dd><dt>Reference number</dt><dd>${e(ex.reference_number||'-')}</dd><dt>Issuer named</dt><dd>${ex.mentions_issuer?'yes':'no'}</dd></dl>
 ${(r.metadata_check||[]).length?`<h3>Details you entered</h3><table class="data"><tr><th>Field</th><th>Entered</th><th>Found</th><th>Result</th></tr>${r.metadata_check.map(f=>`<tr><td>${e(lab(f.field))}</td><td>${e(f.entered)}</td><td>${e(f.found||'-')}<br><small class="muted">${e(f.source)}</small></td><td class="${f.result==='match'?'okc':f.result==='mismatch'?'badc':''}">${e(f.result)}${f.similarity!=null?` (${pct(f.similarity)})`:''}</td></tr>`).join('')}</table>`:''}
 <h3>Document elements</h3><dl class="kv"><dt>QR code</dt><dd>${el.qr_code?(el.qr_is_uowd?'UOWD verification QR':'QR found (not UOWD)'):'not found'}</dd><dt>Seal / stamp</dt><dd>${el.seal_or_stamp?'detected':'not detected'}</dd><dt>Signature lines</dt><dd>${e(el.signature_lines)}</dd><dt>Registry record</dt><dd>${r.registry?.found?(r.registry.signature_valid?'<span class="okc">found, signature valid</span>':'<span class="badc">found, signature does not match</span>'):'not found'}</dd><dt>Tamper probability</dt><dd>${pct(fz.tamper_probability)}</dd><dt>Forensic signals</dt><dd>${e((fz.signals||[]).join('; ')||'none')}</dd></dl></div>
 <div><h3>Suspicious areas</h3>${(r.suspicious_areas||[]).length?`<img class="docimg" src="/api/verification/submissions/${enc(s.id)}/image/annotated" alt="Document with suspicious areas marked"><ol>${r.suspicious_areas.map(a=>`<li>${e(a.kind)} (score ${e(a.score)})</li>`).join('')}</ol>`:`<img class="docimg" src="/api/verification/submissions/${enc(s.id)}/image/corrected" alt="Document as analysed"><p class="small muted">No region was localised${(fz.tamper_probability||0)>=0.5?'; the forensic evidence comes from whole-page features and the Registry comparison':''}.</p>`}
 <h3>Pipeline</h3><ol class="small"><li>Upload: ${e(pl.upload?.mime)}, ${e(pl.upload?.pages)} page(s), ${Math.round((pl.upload?.bytes||0)/1024)} KB${(pl.upload?.warnings||[]).map(w=>`<br><span class="badc">${e(w)}</span>`).join('')}</li><li>Preprocessing: ${e((pl.preprocessing||[]).join('; '))}</li><li>OCR: ${e(pl.ocr_engine)}</li><li>Feature extraction: QR, seal, signature lines, issuer text</li><li>AI detection on the Blackboard: problem <a class="link" href="/console.html#/problem/${e(pl.blackboard_problem)}">${e(pl.blackboard_problem)}</a> (${e((pl.agents||[]).length)} agent activations, verdict ${e(pl.blackboard_verdict)})</li><li>Assessment: ${e(s.label_text)}</li><li>Report: PDF available</li></ol>
 <details><summary>OCR text</summary><pre style="white-space:pre-wrap">${e(ex.ocr_text||'')}</pre></details>
 <h3>Audit trail</h3><table class="data">${(s.audit||[]).map(a=>`<tr><td>${dt(a.ts)}</td><td>${e(a.actor_name)}</td><td><b>${e(a.action)}</b> ${e(a.note||'')}</td></tr>`).join('')}</table></div></div>`;
 d.querySelectorAll('[data-a]').forEach(b=>b.onclick=async()=>{const x=$('#derr');x.classList.add('hidden');try{const r2=await api(`/api/verification/submissions/${enc(s.id)}/decision`,{action:b.dataset.a,note:$('#note').value});showDetail(r2);loadList();loadAnalytics()}catch(err){x.textContent=err.message;x.classList.remove('hidden')}});
 d.scrollIntoView({behavior:'smooth'})}

/* ------------------------------------------------------------------ boot */
(async()=>{try{user=(await api('/api/auth/me')).user;header();
 if(page==='face-login'){if(user){location.href='/chat.html';return}await faceLogin()}
 else if(page==='face')await faceEnrol();else if(page==='biometrics')await bioAdmin();else if(page==='docverify')await docDash()}
 catch(x){main.innerHTML=`<div class="panel pad"><h2>Something went wrong</h2><p>${e(x.message)}</p></div>`}})();
window.addEventListener('pagehide',stopCamera);
