/* Shared archive contract, safe local picks and the native dialog. */
function escapeHtml(value) {
  return String(value ?? "").replace(/[&<>"']/g, c => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"
  })[c]);
}
function safeExternalUrl(raw) {
  if (typeof raw !== "string" || !/^https?:\/\//i.test(raw)) return "";
  try {
    const url = new URL(raw);
    return ["http:", "https:"].includes(url.protocol) && url.hostname ? url.href : "";
  } catch (_) { return ""; }
}
function validReportDate(date) {
  if (typeof date !== "string" || !/^[0-9]{4}-[0-9]{2}-[0-9]{2}$/.test(date) || date.startsWith("0000")) return false;
  const parsed = new Date(date + "T00:00:00Z");
  return !Number.isNaN(parsed.getTime()) && parsed.toISOString().slice(0,10) === date;
}
function validArchiveCode(code) {
  return typeof code === "string" && !/[\r\n]/.test(code) && (code.startsWith("CDJ-") ? /^CDJ-[1-9][0-9]{0,3}-[1-9][0-9]{0,2}$/.test(code) : /^[A-Z]{2,4}-[0-9][A-Z]?$/.test(code));
}
function archiveBaseTags(item, parent) {
  for (const source of [item, parent]) {
    const tags = source && Array.isArray(source.tags) ?
      [...new Set(source.tags.filter(tag => typeof tag === "string" && tag))] : [];
    if (tags.length) return tags;
  }
  return ["strategy", "innovation"];
}
function validArchiveTag(tag) {
  return typeof tag === "string" && tag.length <= 40 && !/[^a-z0-9-]/.test(tag) &&
    /^[a-z0-9]+(?:-[a-z0-9]+)*$/.test(tag);
}
function suggestedArchiveTags(item, base) {
  return [...new Set((Array.isArray(item.suggestedTags) ? item.suggestedTags : [])
    .map(entry => entry && entry.tag).filter(tag => validArchiveTag(tag) && !base.includes(tag)))];
}
function collectExtraTags(base, chosen, input) {
  const raw = input.replace(/[，、]/g, ",").replace(/(?:[ 　]*,)+[ 　]*$/, "");
  const parts = raw === "" || /^[ 　]*$/.test(raw) ? [] : raw.split(",").map(tag => tag.replace(/^[ 　]+|[ 　]+$/g, ""));
  const normalized = parts.map(tag => tag.toLowerCase().replace(/([a-z])[ 　]+(?=[a-z])/g, "$1-"));
  const tags = [...chosen, ...normalized];
  const invalid = tags.findIndex(tag => !validArchiveTag(tag));
  if (invalid >= 0) {
    const value = invalid < chosen.length ? tags[invalid] : parts[invalid-chosen.length];
    const label = value.length > 40 ? value.slice(0, 40) + "…" : value;
    return {error: value ? `標籤「${label}」不能用，請改成小寫英文、數字或連字號。` : "標籤不可為空，請填寫後再試一次。"};
  }
  const extraTags = [...new Set(tags)].filter(tag => !base.includes(tag));
  return extraTags.length > 10 ? {error:"最多新增 10 個標籤，請減少後再試一次。"} : {extraTags, normalized:normalized.join(", ")};
}
function buildArchiveIssueUrl(date, code, target, extraTags = []) {
  if (!validReportDate(date) || !validArchiveCode(code) || !["both","zotero"].includes(target)) throw new Error("典藏格式不符");
  if (!Array.isArray(extraTags) || extraTags.length > 10 || extraTags.some(tag => !validArchiveTag(tag))) throw new Error("標籤格式不符");
  const title = `典藏 ${date} ${code}`;
  const body = `date: ${date}\ncode: ${code}\ntarget: ${target}` +
    (extraTags.length ? `\ntags: ${[...new Set(extraTags)].join(", ")}` : "");
  return "https://github.com/simonyu26/npo-daily-briefing/issues/new?labels=" + encodeURIComponent("典藏") +
    "&title=" + encodeURIComponent(title) + "&body=" + encodeURIComponent(body);
}

const ARCHIVE_PREFIX = "npo-daily-briefing:";
const TARGET_KEY = ARCHIVE_PREFIX + "archive-target:v1";
const PICKS_KEY = ARCHIVE_PREFIX + "picks:v1";
const PENDING_KEY = ARCHIVE_PREFIX + "pending:v1";
const SENT_KEY = ARCHIVE_PREFIX + "sent:v1";
const MAX_PICKS = 20, MAX_ISSUE_URL = 6000;
const archiveMemory = new Map(), archiveVolatile = new Set();
let archiveDialog, archivePending, archiveOpener, archiveView="", archiveListOrigin=false;
let archiveDate="", archiveEntries=new Map(), storageWarning=false;

function stored(key, fallback) {
  if (archiveVolatile.has(key)) return archiveMemory.get(key) ?? fallback;
  try {
    const raw=localStorage.getItem(key);
    return raw===null ? fallback : JSON.parse(raw);
  } catch (_) {
    // Corrupt JSON is an empty record; denied access also leaves this page usable.
    try { localStorage.getItem(key); } catch (_) { storageWarning=true; return archiveMemory.get(key) ?? fallback; }
    return fallback;
  }
}
function saveStored(key, value) {
  archiveMemory.set(key,value);
  try {
    localStorage.setItem(key,JSON.stringify(value));
    archiveVolatile.delete(key);
  } catch (_) { archiveVolatile.add(key); storageWarning=true; }
}
function lastArchiveTarget() {
  // The previous single-item implementation stored a plain string.
  try {
    const raw=localStorage.getItem(TARGET_KEY);
    if (!archiveVolatile.has(TARGET_KEY) && ["both","zotero"].includes(raw)) return raw;
  } catch (_) { storageWarning=true; }
  const target=stored(TARGET_KEY,"both");
  return ["both","zotero"].includes(target)?target:"both";
}
function validDisplayString(value, limit=1000) {
  return typeof value==="string" && value.trim() && value.length<=limit && !/[\r\n]/.test(value);
}
function displayTags(tags) {
  return [...new Set(Array.isArray(tags)?tags.filter(t=>validDisplayString(t,200)):[])].slice(0,100);
}
function validateDisplay(raw) {
  if (!raw || !validDisplayString(raw.title)) return null;
  return {title:raw.title,tags:displayTags(raw.tags),
    suggestions:[...new Set(Array.isArray(raw.suggestions)?raw.suggestions.filter(validArchiveTag):[])].slice(0,100)};
}
function validatePick(raw) {
  if (!raw || !validReportDate(raw.date) || !validArchiveCode(raw.code) || !["both","zotero"].includes(raw.target) ||
      !Array.isArray(raw.extraTags) || raw.extraTags.length>10 || !raw.extraTags.every(validArchiveTag)) return null;
  const display=validateDisplay(raw);
  if (!display) return null;
  const current=validateDisplay(raw.current);
  return {date:raw.date,code:raw.code,target:raw.target,extraTags:[...new Set(raw.extraTags)],...display,
    rev:typeof raw.rev==="string" && raw.rev.length<=100?raw.rev:"",
    changed:raw.changed===true,...(current?{current}:{})};
}
const pickKey = item => item.date+"|"+item.code;
function validPicks(value) {
  if (!Array.isArray(value)) return [];
  const result=new Map();
  for (const raw of value) {
    const item=validatePick(raw);
    if (item && !result.has(pickKey(item))) result.set(pickKey(item),item);
  }
  return [...result.values()].slice(0,MAX_PICKS);
}
function readPicks(){ return validPicks(stored(PICKS_KEY,[])); }
function savePicks(picks){saveStored(PICKS_KEY,picks);}
function revision(){return Date.now().toString(36)+"-"+Math.random().toString(36).slice(2);}
function readSent() {
  const value=stored(SENT_KEY,[]);
  return Array.isArray(value)?value.filter(x=>x&&validReportDate(x.date)&&validArchiveCode(x.code)&&validDisplayString(x.title)).slice(-200):[];
}
function readPending() {
  const value=stored(PENDING_KEY,null);
  if (!value || !Array.isArray(value.items) || !value.items.length || value.items.length>MAX_PICKS) return null;
  const items=validPicks(value.items);
  return items.length===value.items.length && items.every(x=>!x.changed) && buildArchiveBatchIssueUrl(items).length<=MAX_ISSUE_URL?items:null;
}
function buildArchiveBatchIssueUrl(items) {
  if (!Array.isArray(items) || items.length<1 || items.length>MAX_PICKS) throw new Error("典藏格式不符");
  const body=items.map(item=>{
    if (!validReportDate(item.date)||!validArchiveCode(item.code)||!["both","zotero"].includes(item.target)||
        !Array.isArray(item.extraTags)||item.extraTags.length>10||!item.extraTags.every(validArchiveTag)) throw new Error("典藏格式不符");
    const tags=[...new Set(item.extraTags)];
    return `date: ${item.date}\ncode: ${item.code}\ntarget: ${item.target}`+(tags.length?`\ntags: ${tags.join(", ")}`:"");
  }).join("\n\n");
  return "https://github.com/simonyu26/npo-daily-briefing/issues/new?labels="+encodeURIComponent("典藏")+
    "&title="+encodeURIComponent(`典藏 批次 ${items.length} 則`)+"&body="+encodeURIComponent(body);
}
function archiveSendPlan(picks) {
  const eligible=picks.filter(p=>!p.changed), items=[];
  for (const item of eligible) {
    if (buildArchiveBatchIssueUrl([...items,item]).length>MAX_ISSUE_URL) break;
    items.push(item);
  }
  return {items,eligible:eligible.length,url:items.length?buildArchiveBatchIssueUrl(items):""};
}
function snapshot(item,parent) {
  return {title:item.titleZh || item.titleOrig || item.code,tags:archiveBaseTags(item,parent),
    suggestions:suggestedArchiveTags(item,archiveBaseTags(item,parent))};
}
function reconcilePicks() {
  const picks=readPicks(); let changed=false;
  for (const pick of picks) {
    if (pick.code.startsWith("CDJ-") || pick.date!==archiveDate || !archiveEntries.has(pick.code)) continue;
    const current=archiveEntries.get(pick.code), mismatch=pick.title!==current.title;
    if (pick.changed!==mismatch || (mismatch && JSON.stringify(pick.current)!==JSON.stringify(current))) {
      pick.changed=mismatch;pick.rev=revision();
      if (mismatch) pick.current=current; else delete pick.current;
      changed=true;
    }
  }
  if(changed) savePicks(picks);
  return picks;
}
function configureArchivePage(date, entries) {
  archiveDate=date;
  archiveEntries=new Map(entries.filter(e=>e.kind!=="paper" && validArchiveCode(e.item.code)).map(e=>[e.item.code,snapshot(e.item,e.parent)]));
  reconcilePicks();
  document.getElementById("picks-toggle")?.addEventListener("click",event=>openPickList(event.currentTarget));
  window.addEventListener("storage",event=>{
    if (![null,PICKS_KEY,PENDING_KEY,SENT_KEY].includes(event.key)) return;
    reconcilePicks();refreshArchiveButtons();
    if (archiveDialog?.open && archiveView==="list") renderPickList();
    // Do not discard the current form's unsaved input or pending confirmation.
  });
  refreshArchiveButtons();
}
function refreshArchiveButtons() {
  const picks=readPicks(),sent=readSent(),items=new Map(picks.map(p=>[pickKey(p),p]));
  const toggle=document.getElementById("picks-toggle");
  if(toggle) {toggle.textContent="典藏清單 "+picks.length;toggle.disabled=!picks.length&&!readPending();}
  document.querySelectorAll("[data-picks-toggle]").forEach(b=>{b.textContent="已選 "+picks.length+" 則";b.disabled=!picks.length&&!readPending();});
  document.querySelectorAll("[data-archive]").forEach(button=>{
    const code=button.dataset.archive.toUpperCase(), key=(button.dataset.archiveDate || archiveDate)+"|"+code;
    const chosen=items.has(key), complete=sent.some(x=>pickKey(x)===key && x.title===archiveEntries.get(code)?.title);
    button.textContent=chosen?"✓ 已選入":complete?"已送出":(button.dataset.archiveLabel||"典藏");
    button.setAttribute("aria-pressed",String(chosen));
    button.classList.toggle("primary",false);
  });
  const status=document.getElementById("archive-status");
  if(status)status.textContent=storageWarning?"這台裝置無法記住清單，請在離開前送出":"";
}
function archiveSelect(button, selected) {
  button.setAttribute("aria-pressed",String(selected));
  button.textContent=(selected?"✓ ":"")+button.dataset.label;
}
function setupArchiveDialog() {
  if(archiveDialog)return archiveDialog;
  archiveDialog=document.createElement("dialog");
  archiveDialog.id="tag-modal";
  archiveDialog.setAttribute("aria-labelledby","tag-modal-title");
  document.body.append(archiveDialog);
  archiveDialog.addEventListener("cancel",event=>{event.preventDefault();cancelArchiveView();});
  archiveDialog.addEventListener("close",()=>{
    archivePending=null;archiveView="";
    const target=archiveOpener?.isConnected&&!archiveOpener.disabled?archiveOpener:document.querySelector("#article:not([hidden]) #article-title") || document.querySelector("#masthead h1");
    if(target){if(target.matches("h1"))target.tabIndex=-1;target.focus({preventScroll:true});}
    archiveOpener=null;archiveListOrigin=false;
  });
  return archiveDialog;
}
function showArchiveView(html, view) {
  const dialog=setupArchiveDialog();archiveView=view;
  dialog.innerHTML=html;
  if(!dialog.open)dialog.showModal();
  dialog.scrollTop=0;
  dialog.querySelector("#tag-modal-title").focus({preventScroll:true});
  return dialog;
}
function warningMarkup(){return storageWarning?'<p class="dialog-note" role="status">這台裝置無法記住清單，請在離開前送出</p>':"";}
function archiveForm(pick, original, fromList) {
  archivePending={pick, key:original?pickKey(original):null, fromList, original, target:pick.target};
  const sent=readSent().some(v=>pickKey(v)===pickKey(pick)&&v.title===pick.title);
  const heading=original?"修改典藏":sent?"再次典藏":"典藏";
  const chosen=pick.extraTags.filter(t=>pick.suggestions.includes(t)),custom=pick.extraTags.filter(t=>!chosen.includes(t));
  const dialog=showArchiveView(`
    <h2 id="tag-modal-title" tabindex="-1">${heading}</h2>
    <p id="modal-item-title" class="dialog-item"></p>
    ${original?.changed?'<p class="dialog-note">內容已更換，請重新確認</p>':""}${warningMarkup()}
    <fieldset><legend>存到哪裡</legend><div class="archive-options">
      <button class="btn" type="button" data-target="both" data-label="筆記庫＋Zotero" aria-pressed="false">筆記庫＋Zotero</button>
      <button class="btn" type="button" data-target="zotero" data-label="僅 Zotero" aria-pressed="false">僅 Zotero</button>
    </div></fieldset>
    <fieldset><legend>自動加上</legend><div id="modal-base-tags" class="archive-options"></div></fieldset>
    <fieldset id="modal-suggested" hidden><legend>建議標籤</legend><div id="modal-sug-list" class="archive-options"></div></fieldset>
    <fieldset><label for="modal-custom-tags">自己加標籤（選填）</label>
      <div id="modal-tag-error" role="alert"></div>
      <input id="modal-custom-tags" type="text" autocomplete="off" aria-describedby="modal-tag-error modal-tag-note">
      <p id="modal-tag-note" class="dialog-note">以逗號分隔，最多新增 10 個小寫英數及連字號標籤。標籤會公開，請不要寫私人內容。</p>
    </fieldset>
    <div class="dialog-actions"><button type="button" class="btn primary" id="archive-confirm">${original?"儲存修改":"加入清單"}</button>
      ${original?'<button type="button" class="btn" id="archive-remove">從清單移除</button>':""}
      <button type="button" class="btn" id="archive-cancel">取消</button></div>`,"form");
  dialog.querySelector("#modal-item-title").textContent=pick.title;
  dialog.querySelectorAll("[data-target]").forEach(b=>{
    archiveSelect(b,b.dataset.target===pick.target);
    b.addEventListener("click",()=>{archivePending.target=b.dataset.target;dialog.querySelectorAll("[data-target]").forEach(x=>archiveSelect(x,x===b));});
  });
  dialog.querySelector("#modal-base-tags").innerHTML=pick.tags.map(tag=>`<span class="tag-chip">${escapeHtml(tag)}</span>`).join("");
  dialog.querySelector("#modal-suggested").hidden=!pick.suggestions.length;
  dialog.querySelector("#modal-sug-list").innerHTML=pick.suggestions.map(tag=>
    `<button type="button" class="btn" data-tag="${escapeHtml(tag)}" data-label="${escapeHtml(tag)}" aria-pressed="false">${escapeHtml(tag)}</button>`).join("");
  dialog.querySelectorAll("[data-tag]").forEach(b=>{
    archiveSelect(b,chosen.includes(b.dataset.tag));
    b.addEventListener("click",()=>archiveSelect(b,b.getAttribute("aria-pressed")!=="true"));
  });
  const input=dialog.querySelector("#modal-custom-tags");input.value=custom.join(", ");
  input.addEventListener("keydown",event=>{if(event.key==="Enter"&&!event.isComposing&&event.keyCode!==229){event.preventDefault();confirmTagModal();}});
  dialog.querySelector("#archive-confirm").addEventListener("click",confirmTagModal);
  dialog.querySelector("#archive-cancel").addEventListener("click",cancelArchiveView);
  dialog.querySelector("#archive-remove")?.addEventListener("click",()=>removePick(archivePending.key,fromList));
}
function openTagModal(item,parent,date,opener=document.activeElement) {
  if(setupArchiveDialog().open)return;
  archiveOpener=opener;archiveListOrigin=false;
  const original=reconcilePicks().find(p=>p.date===date&&p.code===item.code);
  archiveForm({date,code:item.code,target:original?.target||lastArchiveTarget(),extraTags:original?.extraTags||[],...snapshot(item,parent)},original,false);
}
function showArchiveError(error,input,message) {
  error.textContent=message;input.focus({preventScroll:true});
  input.scrollIntoView({block:"nearest"});error.scrollIntoView({block:"nearest"});
}
function confirmTagModal() {
  if(!archivePending||archiveView!=="form"||!archiveDialog.open)return;
  const error=archiveDialog.querySelector("#modal-tag-error"),input=archiveDialog.querySelector("#modal-custom-tags");
  const chosen=Array.from(archiveDialog.querySelectorAll("[data-tag][aria-pressed=true]"),b=>b.dataset.tag);
  const {pick,target,fromList}=archivePending,result=collectExtraTags(pick.tags,chosen,input.value);
  if(result.error){showArchiveError(error,input,result.error);return;}
  input.value=result.normalized;
  const latest=reconcilePicks(), index=latest.findIndex(p=>pickKey(p)===pickKey(pick));
  if(index<0&&latest.length>=MAX_PICKS){showArchiveError(error,input,"清單已滿 20 則，請先送出。");return;}
  // A simultaneous content replacement must be reviewed rather than overwritten.
  if(index>=0 && latest[index].changed && latest[index].current?.title!==pick.title){
    showArchiveError(error,input,"內容已更換，請取消後重新修改。");return;
  }
  const item=validatePick({...pick,target,extraTags:result.extraTags,rev:revision(),changed:false,current:null});
  if(!item){showArchiveError(error,input,"典藏格式不符，請確認後再試一次。");return;}
  if(index>=0)latest[index]=item;else latest.push(item);
  savePicks(latest);saveStored(TARGET_KEY,item.target);
  archivePending=null;refreshArchiveButtons();
  if(fromList)renderPickList(pickKey(item));else archiveDialog.close();
}
function openPickList(opener) {
  if(setupArchiveDialog().open)return;
  archiveOpener=opener;archiveListOrigin=true;
  if(readPending())renderConfirmation();else renderPickList();
}
function cancelArchiveView() {
  if(archiveView==="form"&&archivePending?.fromList){const key=archivePending.key;archivePending=null;renderPickList(key);}
  else archiveDialog.close();
}
function removePick(key,fromList=true) {
  const picks=reconcilePicks(),index=picks.findIndex(p=>pickKey(p)===key);
  if(index>=0)picks.splice(index,1);
  savePicks(picks);archivePending=null;refreshArchiveButtons();
  if(!picks.length||!fromList)archiveDialog.close();
  else renderPickList(picks[index]?pickKey(picks[index]):null);
}
function editPick(key) {
  const item=reconcilePicks().find(p=>pickKey(p)===key);
  if(!item){renderPickList();return;}
  const info=archiveDate===item.date&&archiveEntries.has(item.code)?archiveEntries.get(item.code):item.current||item;
  archiveForm({...item,...info,changed:false},item,true);
}
function renderPickList(focusKey=null) {
  const picks=reconcilePicks(), plan=archiveSendPlan(picks),crossDate=new Set(picks.map(p=>p.date)).size>1;
  const extra=plan.eligible-plan.items.length;
  const dialog=showArchiveView(`<h2 id="tag-modal-title" tabindex="-1">典藏清單 ${picks.length}</h2>${warningMarkup()}
    <div id="pick-rows">${picks.map(p=>`<section class="pick-row" data-key="${escapeHtml(pickKey(p))}">
      <div class="pick-details"><h3>${escapeHtml(p.title)}</h3>
      <p class="dialog-note">${crossDate||p.date!==archiveDate?escapeHtml(p.date)+"・":""}${p.target==="both"?"筆記庫＋Zotero":"僅 Zotero"}</p>
      ${p.changed?'<p class="pick-warning">內容已更換，請重新確認</p>':""}
      <div class="archive-options">${[...new Set([...p.tags,...p.extraTags])].map(t=>`<span class="tag-chip">${escapeHtml(t)}</span>`).join("")}</div></div>
      <div class="pick-row-actions"><button type="button" class="btn pick-edit">修改</button><button type="button" class="btn pick-remove">移除</button></div></section>`).join("")}</div>
    ${picks.some(p=>p.changed)?'<p class="dialog-note">'+(plan.items.length?"內容已更換的項目須重新確認，其他項目仍可送出。":"請先按「修改」確認內容，才能送出。")+'</p>':""}
    <div class="dialog-actions">${extra>0?`<p class="dialog-note pick-length-note">網址長度限制，其餘 ${extra} 則留在清單。</p>`:""}<button type="button" class="btn primary" id="picks-send"${plan.items.length?"":" disabled"}>${extra>0?"先送前 "+plan.items.length+" 則":"送出 "+plan.items.length+" 則"}</button><button class="btn" type="button" id="picks-close">關閉</button></div>`,"list");
  dialog.querySelectorAll(".pick-row").forEach(row=>{
    row.querySelector(".pick-edit").addEventListener("click",()=>editPick(row.dataset.key));
    row.querySelector(".pick-remove").addEventListener("click",()=>removePick(row.dataset.key));
  });
  dialog.querySelector("#picks-close").addEventListener("click",()=>dialog.close());
  dialog.querySelector("#picks-send").addEventListener("click",sendPicks);
  if(focusKey)Array.from(dialog.querySelectorAll(".pick-row")).find(row=>row.dataset.key===focusKey)?.querySelector(".pick-edit").focus();
}
function sendPicks() {
  const plan=archiveSendPlan(reconcilePicks());
  if(!plan.items.length){renderPickList();return;}
  saveStored(PENDING_KEY,{items:plan.items});
  window.open(plan.url,"_blank","noopener");
  renderConfirmation();
}
function renderConfirmation() {
  const items=readPending();
  if(!items){renderPickList();return;}
  const dialog=showArchiveView(`<h2 id="tag-modal-title" class="submit-confirm-title" tabindex="-1">在 GitHub 按下 Submit 了嗎？</h2>
    <p class="dialog-item">本次送出 ${items.length} 則</p>${warningMarkup()}
    <div class="dialog-actions"><button type="button" class="btn primary" id="picks-submitted">已送出</button><button type="button" class="btn" id="picks-not-yet">還沒</button></div>
    <a class="retry-github" target="_blank" rel="noopener noreferrer" href="${escapeHtml(buildArchiveBatchIssueUrl(items))}">再開一次 GitHub</a>`,"confirm");
  dialog.querySelector("#picks-submitted").addEventListener("click",()=>{
    const sent=readSent(), snapshots=new Map(items.map(p=>[pickKey(p),p]));
    const remaining=reconcilePicks().filter(p=>{
      const former=snapshots.get(pickKey(p));
      return !former||JSON.stringify(p)!==JSON.stringify(former);
    });
    for(const item of items){
      const i=sent.findIndex(x=>pickKey(x)===pickKey(item));if(i>=0)sent.splice(i,1);
      sent.push({date:item.date,code:item.code,title:item.title});
    }
    savePicks(remaining);saveStored(SENT_KEY,sent.slice(-200));
    if(JSON.stringify(readPending())===JSON.stringify(items))saveStored(PENDING_KEY,null);
    refreshArchiveButtons();if(remaining.length)renderPickList();else dialog.close();
  });
  dialog.querySelector("#picks-not-yet").addEventListener("click",()=>{if(JSON.stringify(readPending())===JSON.stringify(items))saveStored(PENDING_KEY,null);renderPickList();});
}
