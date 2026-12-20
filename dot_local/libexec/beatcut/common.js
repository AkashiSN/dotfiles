// beatcut の画面で共有する JavaScript（page.html / join.html が /common.js で読む）。
// $ ・showErr ・saveQueue（自動保存の列）・drawWave（波形）を置く
const $=id=>document.getElementById(id);
// サーバーから受けた文字（エラー・タイムラインの名前など）は、HTML として解釈させずに入れる
function showErr(el,msg){const e=document.createElement('span');e.className='err';e.textContent=msg;el.replaceChildren(e)}
// ---------- 自動保存（ページ全体で 1 本の列） ----------
// put(宛先, 中身, 応答を受ける関数): 300ms 待ってから列に入れる。列は同じ宛先の未送信分を最新だけ残し、1 件ずつ順に送る。
// 直前に送ったのと同じ中身は送らない。drain(): beforeFlush で登録した関数で今の状態を put させてから、待っている分も列の分も
// 送り、送っている途中の分も含めて終わるのを待つ（このサーバーの中のリンクで移る前）。flush(): drain と同じく今の状態を put
// させてから、待たずに sendBeacon で送り切る（リロード・閉じる前。scroll のようにイベントが後から来るものもここで拾う）。
// 送る中身には、この画面の名前（_page）と画面の中で増えていく番号（_seq。put した順）を付ける。flush の sendBeacon は送っている
// 途中の分を待たないので届く順が逆になりうるが、サーバーは同じ画面から書いた番号より古いものを書かない（server.py の in_order）。
// claim(宛先, 中身): その宛先の未送信分を捨てて中身を送り済みとみなし、送っている途中の分が終わるのを待つ（中身を別の要求で
// 一緒に送るとき。列の古い分が後から届いて上書きしない）。release(宛先): その要求が失敗したとき、送り済みの印を外す
const saveQueue=(()=>{
const WAIT=300,timers=new Map(),waiting=new Map(),pend=new Map(),last=new Map(),hooks=[],idle=[];let busy=false,seq=0;
const PAGE=(crypto.randomUUID&&crypto.randomUUID())||(Date.now().toString(36)+Math.random().toString(36).slice(2));
const abs=u=>new URL(u,location.href).href;
const show=(t,err)=>{const el=$('saveSt');if(!el)return;el.textContent=t;el.classList.toggle('err',!!err)};
function enqueue(url,item){pend.delete(url);pend.set(url,item);pump()}
async function pump(){if(busy)return;busy=true;
while(pend.size){const[url,{body,cb}]=pend.entries().next().value;pend.delete(url);show('保存しています…');
try{const r=await fetch(url,{method:'POST',headers:{'Content-Type':'application/json'},body});const j=await r.json().catch(()=>({}));
if(!r.ok||j.error){last.delete(url);show('保存できません: '+(j.error||r.status),true)}else{show('変更は自動で保存');if(cb)cb(j)}}catch(e){last.delete(url);show('サーバーに繋がらず保存できません',true)}}
busy=false;idle.splice(0).forEach(f=>f())}
function claim(url,obj){url=abs(url);clearTimeout(timers.get(url));timers.delete(url);waiting.delete(url);pend.delete(url);last.set(url,JSON.stringify(obj));
if(!busy&&!timers.size&&!pend.size)show('変更は自動で保存');return busy?new Promise(r=>idle.push(r)):Promise.resolve()}
function put(url,obj,cb){url=abs(url);const sig=JSON.stringify(obj);if(last.get(url)===sig)return;last.set(url,sig);
const body=JSON.stringify({...obj,_page:PAGE,_seq:++seq});waiting.set(url,{body,cb});clearTimeout(timers.get(url));show('保存を待っています…');
timers.set(url,setTimeout(()=>{timers.delete(url);const it=waiting.get(url);waiting.delete(url);enqueue(url,it)},WAIT))}
function release(url){last.delete(abs(url))}
function known(url,obj){last.set(abs(url),JSON.stringify(obj))}
function beforeFlush(fn){hooks.push(fn)}
function now(){hooks.forEach(fn=>fn());timers.forEach(t=>clearTimeout(t));timers.clear();waiting.forEach((it,u)=>{pend.delete(u);pend.set(u,it)});waiting.clear()}
function drain(){now();pump();return busy?new Promise(r=>idle.push(r)):Promise.resolve()}
function flush(){now();
pend.forEach(({body},u)=>{let ok=false;try{ok=navigator.sendBeacon(u,new Blob([body],{type:'application/json'}))}catch(e){}
if(!ok)fetch(u,{method:'POST',keepalive:true,headers:{'Content-Type':'application/json'},body}).catch(()=>{})});pend.clear()}
return{put,known,claim,release,drain,flush,beforeFlush}})();
function drawWave(cv,peaks,dur,marks){let r=devicePixelRatio||1;if(cv.clientWidth*r>30000)r=30000/cv.clientWidth;cv.width=cv.clientWidth*r;cv.height=(cv.clientHeight||90)*r;const c=cv.getContext('2d');c.clearRect(0,0,cv.width,cv.height);c.fillStyle=getComputedStyle(document.body).color;c.globalAlpha=.55;const n=peaks.length,W=cv.width;if(n>=W){for(let x=0;x<W;x++){let m=0;for(let i=Math.floor(x*n/W),e=Math.floor((x+1)*n/W);i<e;i++)if(peaks[i]>m)m=peaks[i];const h=m*cv.height*.9;c.fillRect(x,(cv.height-h)/2,1,h)}}else{const w=W/n;peaks.forEach((p,i)=>{const h=p*cv.height*.9;c.fillRect(i*w,(cv.height-h)/2,Math.max(w,1),h)})}c.globalAlpha=.25;(marks||[]).forEach(t=>c.fillRect(cv.width*t/dur,0,r,cv.height))}
