(function(){
"use strict";
const TOKEN=document.querySelector('meta[name="cl-token"]').content;
const $=id=>document.getElementById(id);
const STEPS=["Inspect workbook","Recognize source schema","Profile data quality","Resolve mapping issues","Validate reporting month","Build eligible visits","Calculate monitoring compliance","Calculate set completeness","Generate management workbook","Verify calculations and workbook","Publish completed report"];
const LABELS={completed:"Completed",partial:"Partially Completed",needs_review:"Needs User Review",failed:"Failed",cancelled:"Cancelled"};
let fileId=null,jobId=null,poller=null,lastResult=null,pre=null,busy=false,kind=null;

function api(method,path,body){
  return fetch(path,{method:method,headers:{"X-CL-Token":TOKEN,"Content-Type":"application/json"},body:body?JSON.stringify(body):undefined})
    .then(r=>r.json().then(j=>{if(!r.ok)throw new Error(j.error||"Request failed");return j;}));
}
function el(tag,cls,text){const e=document.createElement(tag);if(cls)e.className=cls;if(text!==undefined)e.textContent=text;return e;}
function fmtSize(n){return n>1048576?(n/1048576).toFixed(1)+" MB":(n/1024).toFixed(0)+" KB";}
function fmt(n){return typeof n==="number"?n.toLocaleString():String(n);}
function show(id,v){$(id).hidden=!v;}

setInterval(()=>{api("GET","/api/ping").catch(()=>{});},20000);api("GET","/api/ping").catch(()=>{});
$("btnPick").onclick=()=>$("file").click();
$("file").onchange=()=>{const f=$("file").files[0];if(f)upload(f);};
$("btnClear").onclick=()=>{api("POST","/api/clear",{}).finally(resetAll);};
$("btnRevalidate").onclick=()=>runPreflight();
$("btnRetry").onclick=()=>{if(pre)runPreflight();};

function resetAll(){
  fileId=null;pre=null;lastResult=null;$("file").value="";show("btnClear",false);
  ["cardPre","cardAssist","cardMonths","cardGen","done"].forEach(i=>show(i,false));
  $("fileInfo").textContent="No file selected. Only .xlsx workbooks are accepted. Nothing leaves this computer; your file is never modified.";
  clearResult();
}
function clearResult(){$("downloads").innerHTML="";$("doneInfo").innerHTML="";$("valDetail").hidden=true;show("done",false);show("btnRetry",false);}

function upload(f){
  if(!/\.xlsx$/i.test(f.name)){$("fileInfo").textContent="Only .xlsx workbooks are accepted.";return;}
  clearResult();
  $("fileInfo").textContent="Loading "+f.name+" ("+fmtSize(f.size)+") ...";
  const bar=$("uploadBar");bar.hidden=false;bar.firstElementChild.style.width="0";
  const x=new XMLHttpRequest();
  x.open("POST","/api/upload?name="+encodeURIComponent(f.name));
  x.setRequestHeader("X-CL-Token",TOKEN);
  x.upload.onprogress=e=>{if(e.lengthComputable)bar.firstElementChild.style.width=(100*e.loaded/e.total)+"%";};
  x.onload=()=>{
    bar.hidden=true;let j={};try{j=JSON.parse(x.responseText);}catch(e){}
    if(x.status!==200){$("fileInfo").textContent=j.error||"Upload failed.";return;}
    fileId=j.file_id;$("fileInfo").textContent=j.name+" — "+fmtSize(j.size)+" — .xlsx";show("btnClear",true);runPreflight();
  };
  x.onerror=()=>{bar.hidden=true;$("fileInfo").textContent="Upload failed.";};
  x.send(f);
}

/* ---------------- job runner (one job at a time) ---------------- */
function setBusy(b){busy=b;$("btnGen").disabled=b||!canGenerate();$("btnRevalidate").disabled=b;}
function startJob(path,body,k){
  kind=k;clearTimeout(poller);
  return api("POST",path,body).then(j=>{jobId=j.job_id;poll();}).catch(e=>{setBusy(false);$("stage").textContent=e.message;$("preStatus").textContent=e.message;});
}
function renderSteps(idx){
  const ol=$("steps");ol.innerHTML="";
  STEPS.forEach((s,i)=>{const li=el("li",i<idx?"done":(i===idx?"current":""),(i<idx?"✓ ":"")+(i+1)+". "+s);ol.appendChild(li);});
}
function poll(){
  clearTimeout(poller);
  api("GET","/api/job/"+jobId).then(j=>{
    const idx=Math.max(0,STEPS.indexOf(j.stage));
    const txt=j.stage+(j.fraction!=null&&j.state==="running"?" — "+Math.round(j.fraction*100)+"%":"")+"  ("+j.elapsed+" s)";
    if(kind==="generate"){renderSteps(idx);$("stage").textContent=txt;}else{$("preStatus").textContent="Scanning the whole workbook: "+txt;}
    const bar=kind==="generate"?$("genBar"):$("preBar");bar.hidden=false;
    if(j.fraction==null){bar.classList.add("indeterminate");}else{bar.classList.remove("indeterminate");bar.firstElementChild.style.width=(100*j.fraction)+"%";}
    if(["queued","running","cancelling"].includes(j.state)){poller=setTimeout(poll,700);return;}
    bar.hidden=true;show("btnCancel",false);setBusy(false);
    if(kind==="preflight")donePre(j);else finish(j);
  }).catch(e=>{$("stage").textContent=e.message;poller=setTimeout(poll,2000);});
}

/* ---------------- preflight + assistant ---------------- */
function runPreflight(){
  if(!fileId||busy)return;
  clearResult();setBusy(true);show("cardPre",true);show("cardAssist",false);show("cardMonths",false);show("cardGen",false);
  $("dash").hidden=true;show("readyBanner",false);$("preStatus").textContent="Starting complete scan ...";
  startJob("/api/preflight",{file_id:fileId},"preflight");
}
function donePre(j){
  const r=j.result||{};
  if(r.status!=="preflight"){
    $("preStatus").textContent=(LABELS[r.status]||"Failed")+" — "+(r.message||j.message||"The workbook could not be checked.");
    (r.errors||[]).forEach(e=>$("preStatus").appendChild(el("div","notice","ERROR: "+e)));return;
  }
  pre=r;$("preStatus").textContent="Complete scan finished"+(r.reused_stage?" (previously staged data reused)":"")+". Nothing was modified.";
  const tb=$("dash").querySelector("tbody");tb.innerHTML="";
  r.dashboard.forEach(d=>{const tr=el("tr");tr.appendChild(el("td",null,d.item));tr.appendChild(el("td",d.status,d.result));tb.appendChild(tr);});
  show("dash",true);
  const b=$("readyBanner");b.hidden=false;
  const k=r.ready==="Yes"?"yes":(r.ready==="Needs Review"?"review":"no");b.className="banner "+k;
  b.textContent=r.ready==="Yes"?"Ready to generate.":(r.ready==="Needs Review"?"Needs review: resolve the items below before generating.":"Not ready: a blocking problem must be fixed (see below).");
  renderColumns(r);renderIssues(r.issues);renderMonths(r);show("cardAssist",true);show("cardMonths",true);show("cardGen",true);
  renderSteps(-1);$("btnGen").disabled=!canGenerate();
}
function renderColumns(r){
  const tb=$("cols").querySelector("tbody");tb.innerHTML="";
  (r.columns||[]).forEach(c=>{
    const tr=el("tr");
    tr.appendChild(el("td",null,c.sheet));tr.appendChild(el("td",null,c.header));tr.appendChild(el("td",null,c.canonical||"—"));
    tr.appendChild(el("td",null,c.role+(c.mandatory?" (mandatory)":"")));
    tr.appendChild(el("td",null,c.approval_required?"Approval required":(c.profile_approved?"Approved profile":"—")));
    const td=el("td");
    if(c.action==="ignored"&&c.level!=="I"){td.appendChild(actionBtn("Restore","ghost",()=>post("/api/column/ignore",{header:c.header,restore:true}).then(()=>runPreflight()).catch(e=>alert(e.message))));}
    else if(c.action==="review"||c.action==="info"||(c.action==="mapped"&&c.ignorable&&c.role==="Optional")){
      if(c.action==="review")td.appendChild(actionBtn("Review Mapping","ghost",()=>$("cardAssist").scrollIntoView()));
      if(c.ignorable)td.appendChild(actionBtn("Ignore Column","ghost",()=>post("/api/column/ignore",{header:c.header}).then(()=>runPreflight()).catch(e=>alert(e.message))));
    }else if(c.action==="approve"){td.appendChild(actionBtn("Review Mapping","ghost",()=>$("cardAssist").scrollIntoView()));}
    else if(c.mandatory||!c.ignorable){td.appendChild(el("span","pill ok","Required"));}
    tr.appendChild(td);tb.appendChild(tr);
  });
  show("cols",(r.columns||[]).length>0);show("colsTitle",true);show("colsHelp",true);
  const ps=r.parameter_sources;const n=$("srcNote");
  if(ps){n.hidden=false;n.textContent="Machine-first source policy applied automatically to the whole file (no per-row prompts): machine "+fmt(ps.total.machine)+", primary fallback "+fmt(ps.total.primary)+", missing "+fmt(ps.total.missing)+", primary/machine disagreements "+fmt(ps.total.disagree)+" parameter readings.";}
}
function canGenerate(){return !!pre&&pre.ready==="Yes"&&selectedMonths().length>0&&!busy;}
function reviewer(){return $("reviewer").value.trim();}
function actionBtn(label,cls,fn){const b=el("button","btn "+cls,label);b.type="button";b.onclick=fn;return b;}
function post(path,body){return api("POST",path,Object.assign({file_id:fileId},body));}
function renderIssues(list){
  const box=$("issues");box.innerHTML="";
  const groups=[["block","Must block affected calculations"],["review","Requires your review"],["auto","Resolved automatically"]];
  groups.forEach(([cat,title])=>{
    const items=list.filter(i=>i.category===cat);if(!items.length)return;
    const open=items.filter(i=>!i.resolved).length;
    box.appendChild(el("div","group-title",title+" ("+items.length+(cat!=="auto"?", "+open+" open":"")+")"));
    items.forEach(i=>box.appendChild(issueCard(i)));
  });
  if(!list.length)box.appendChild(el("p","muted","No issues found."));
}
function issueCard(i){
  const c=el("div","issue "+i.category);
  const h=el("h3");h.appendChild(el("span","tag",i.category==="auto"?"Auto":(i.category==="review"?"Review":"Blocked")));h.appendChild(document.createTextNode(i.title));c.appendChild(h);
  const dl=el("dl");
  const add=(k,v)=>{if(v===undefined||v===null||v===""||(Array.isArray(v)&&!v.length))return;dl.appendChild(el("dt",null,k));dl.appendChild(el("dd",null,Array.isArray(v)?v.join(", "):String(v)));};
  add("Detected",i.detail);add("Suggested",i.suggestion);add("Why it matters",i.why);
  if(i.rows)add("Affected rows",fmt(i.rows));if(i.visits)add("Affected visits",fmt(i.visits));
  add("Months",i.months);add("Worksheets",i.sheets);
  if(i.denominator_impact!=null)add("Denominator impact",fmt(i.denominator_impact)+" visit(s) would leave the denominator if unresolved");
  add("Approval required",i.requires_approval?"Yes (reviewer name + reason)":"No");
  c.appendChild(dl);
  if(i.resolved){c.appendChild(el("div","resolved","Resolved: "+(i.resolution||"")));return c;}
  const reasonIn=el("input");reasonIn.type="text";reasonIn.placeholder="Reason or reference";reasonIn.maxLength=200;
  const needsReason=()=>{if(reviewer().length<2||reasonIn.value.trim().length<3){alert("Enter the reviewer name (above) and a reason or reference.");return false;}return true;};
  const done=()=>runPreflight();
  const p=i.payload||{};
  if(i.kind==="conditional_mapping"){
    const f=el("div","actions");f.appendChild(reasonIn);
    f.appendChild(actionBtn("Accept verified mapping","primary",()=>{if(needsReason())post("/api/mapping/approve",{canonical:p.canonical,header:p.header,profile:p.profile,reviewer:reviewer(),reason:reasonIn.value}).then(done).catch(e=>alert(e.message));}));
    f.appendChild(actionBtn("Keep unresolved","ghost",()=>{c.appendChild(el("div","muted","Left unresolved: generation stays blocked."));}));
    c.appendChild(f);
  }else if(i.kind==="missing_required_field"||i.kind==="unknown_header"){
    const f=el("div","actions");
    const hdr=el("select");const target=el("select");
    if(i.kind==="missing_required_field"){(i.candidates||[]).forEach(h=>{const o=el("option",null,h);o.value=h;hdr.appendChild(o);});f.appendChild(hdr);}
    else{target.appendChild(el("option",null,"Choose target field ..")).value="";(i.candidates||[]).forEach(h=>{const o=el("option",null,h);o.value=h;target.appendChild(o);});f.appendChild(target);}
    if(i.kind==="missing_required_field"&&!(i.candidates||[]).length){f.appendChild(el("span","muted","No candidate columns. Use Change File."));}
    else{f.appendChild(reasonIn);
      f.appendChild(actionBtn("Save approved mapping","primary",()=>{
        const canonical=i.kind==="missing_required_field"?p.canonical:target.value,header=i.kind==="missing_required_field"?hdr.value:p.header;
        if(!canonical){alert("Choose the target field.");return;}
        if(needsReason())post("/api/mapping/approve",{canonical:canonical,header:header,profile:p.profile,reviewer:reviewer(),reason:reasonIn.value}).then(done).catch(e=>alert(e.message));}));}
    f.appendChild(actionBtn("Change File","ghost",()=>$("btnClear").click()));
    c.appendChild(f);
  }else if(i.kind==="header_collision"){
    const f=el("div","actions");const sel=el("select");(p.headers||[]).forEach(h=>{const o=el("option",null,h);o.value=h;sel.appendChild(o);});f.appendChild(sel);
    f.appendChild(actionBtn("Use selected column for this run","primary",()=>post("/api/mapping/select",{canonical:p.canonical,header:sel.value,profile:p.profile}).then(done).catch(e=>alert(e.message))));
    c.appendChild(f);
  }else if(p.policy){
    const f=el("div","actions");f.appendChild(reasonIn);
    f.appendChild(actionBtn("Exclude / approve under explicit policy","primary",()=>{if(needsReason())post("/api/policy/approve",{policy:p.policy,reviewer:reviewer(),reason:reasonIn.value}).then(done).catch(e=>alert(e.message));}));
    f.appendChild(actionBtn("Change File","ghost",()=>$("btnClear").click()));
    c.appendChild(f);
  }else{
    const f=el("div","actions");f.appendChild(actionBtn("Change File","ghost",()=>$("btnClear").click()));f.appendChild(actionBtn("Retry Validation","ghost",done));c.appendChild(f);
  }
  return c;
}
function renderMonths(r){
  const box=$("monthList");box.innerHTML="";
  r.months.forEach(m=>{const l=el("label");l.className="chk";const cb=el("input");cb.type="checkbox";cb.value=m.key;cb.checked=r.months.length===1;cb.onchange=()=>{$("btnGen").disabled=!canGenerate();};
    l.appendChild(cb);l.appendChild(document.createTextNode(" "+m.label+" ("+fmt(m.visits)+" visits)"));box.appendChild(l);});
  $("monthNote").textContent=(r.months.length?"Select one or more months. ":"No month with a valid admission timestamp was found. ")+(r.latest_vital?"Source data end at "+r.latest_vital+". Confirm the period (use a cutoff for a partial month).":"");
}
function selectedMonths(){return Array.from($("monthList").querySelectorAll("input:checked")).map(c=>{const [y,m]=c.value.split("-");return {year:+y,month:+m};});}

/* ---------------- generation ---------------- */
$("btnGen").onclick=()=>{
  if(!canGenerate())return;
  clearResult();setBusy(true);show("btnCancel",true);renderSteps(0);$("stage").textContent="Starting ...";
  startJob("/api/generate",{file_id:fileId,months:selectedMonths(),cutoff:$("cutoff").value||null},"generate");
};
$("btnCancel").onclick=()=>{if(jobId)api("POST","/api/cancel/"+jobId,{});$("stage").textContent="Cancelling safely ...";};

function finish(j){
  lastResult=j.result||{status:j.state,message:j.message};
  const r=lastResult;const st=r.status||j.state;show("done",true);
  $("downloads").innerHTML="";
  const b=$("doneBanner");b.className="banner "+st;b.textContent=(LABELS[st]||st)+" — "+(r.message||j.message||"");
  const info=$("doneInfo");info.innerHTML="";
  const results=r.results||[r];
  results.forEach(x=>{
    const label=x.year?(["January","February","March","April","May","June","July","August","September","October","November","December"][x.month-1]+" "+x.year):"";
    if(results.length>1)info.appendChild(el("h3",null,label+" — "+(LABELS[x.status]||x.status)+": "+(x.message||"")));
    (x.warnings||[]).forEach(w=>info.appendChild(el("div","notice","WARNING: "+w)));
    (x.errors||[]).forEach(w=>info.appendChild(el("div","notice","ERROR: "+w)));
    (x.diagnostics||[]).forEach(w=>info.appendChild(el("div","notice","DIAGNOSTIC: "+w)));
    // KPI dashboard ONLY when a verified file exists for this month
    if(x.file&&x.summary&&["completed","partial"].includes(x.status)){
      const g=el("div","grid");
      [["Eligible visits",x.summary.visits_eligible],["Due visits",x.summary.main_due_visits!=null?(x.summary.main_due_visits+x.summary.main_not_verifiable_visits):"n/a"],
       ["Not Due visits",x.summary.main_not_due_visits],
       ["MAIN compliance (due visits)",x.set_status==="calculated"?(x.main_compliance_pct!=null?x.main_compliance_pct.toFixed(2)+"%":"N/A"):"Not Verifiable"],
       ["Historical monitoring (comparison only)",x.compliance_pct!=null?x.compliance_pct.toFixed(2)+"%":"n/a"]]
       .forEach(([l,v])=>{const k=el("div","kpi");k.appendChild(el("b",null,fmt(v)));k.appendChild(el("span",null,l));g.appendChild(k);});
      info.appendChild(g);
    }
  });
  // Download buttons exist ONLY for verified files of a completed/partial job
  const files=(r.files||[]);
  if(["completed","partial"].includes(j.state)&&files.length){
    files.forEach((name,i)=>{const a=el("a","btn primary","Download "+name);a.href="/api/download/"+jobId+"?i="+i+"&t="+encodeURIComponent(TOKEN);a.setAttribute("download",name);$("downloads").appendChild(a);});
  }
  show("btnRetry",["failed","cancelled","needs_review"].includes(st));
  if(st==="needs_review"&&r.results){const iss=(r.results[0]||{}).issues;if(iss&&pre){pre.issues=iss;renderIssues(iss);}}
}
$("btnVal").onclick=()=>{
  const d=$("valDetail");d.hidden=!d.hidden;if(d.hidden||!lastResult)return;d.innerHTML="";
  const add=(title,rows)=>{d.appendChild(el("h3",null,title));const t=el("table","tbl");rows.forEach(([a,b,c])=>{const tr=el("tr");tr.appendChild(el("td",null,a));tr.appendChild(el("td",null,b));if(c!==undefined)tr.appendChild(el("td",null,c));t.appendChild(tr);});d.appendChild(t);};
  (lastResult.results||[lastResult]).forEach(x=>{
    const t=x.year?(" "+x.month+"/"+x.year):"";
    if(x.summary)add("Aggregate counts"+t+" (non-identifying)",Object.entries(x.summary).map(([k,v])=>[k.replace(/_/g," "),fmt(v)]));
    if(x.reconciliation&&x.reconciliation.length)add("Reconciliation"+t,x.reconciliation.map(y=>[y.check,y.ok?"PASS":"FAIL",y.detail]));
    if(x.verification&&x.verification.length)add("Output verification"+t,x.verification.map(y=>[y.check,y.ok?"PASS":"FAIL",y.detail]));
  });
};
$("btnFolder").onclick=()=>api("POST","/api/open-folder",{}).then(j=>{if(!j.ok)alert("Output folder: "+j.path);});
$("btnExit").onclick=()=>{if(!confirm("Exit the application? Any running job will be stopped."))return;
  api("POST","/api/exit",{}).finally(()=>{document.body.innerHTML="<main><section class='card'><h2>Application closed</h2><p>You can close this browser tab.</p></section></main>";});};
})();
