"""Read-only LinkedIn Posts UI adapters for visible cards and their own permalinks."""

# ruff: noqa: E501
# Only outer post identity, actor timestamp links and the commentary container are trusted
# for structure. Never follow a link or click a control supplied in a post's body.
_CARDS = r"""
const excluded='aside,nav,footer,[role=dialog],[aria-hidden=true],[hidden],[class*=msg-overlay],blockquote,.comments-comments-list';
const visible=e=>e.getClientRects().length&&!e.closest(excluded)&&getComputedStyle(e).visibility==="visible";
const main=[...document.querySelectorAll('main,[role=main]')].find(visible);
const shell=[...document.querySelectorAll('h1,h2,[role=alert],[role=dialog],.artdeco-empty-state')]
 .filter(e=>!e.closest('[class*=msg-overlay]')).map(e=>e.innerText).join('\n').slice(0,3000);
const login=!!document.querySelector('input[type=password],iframe[src*=captcha],iframe[src*=challenge]');
const roots='article,[role=article],.feed-shared-update-v2,[data-view-name="feed-full-update"],.reusable-search__result-container,li.search-results__list-item,section div[role=listitem]';
const cards=main?[...main.querySelectorAll(roots)].filter(e=>visible(e)&&!e.parentElement.closest(roots)):[];

const more=/more actions|more options|open control menu|другие действия|дополнительные действия|открыть меню|^ещ[её]$/i;
const trigger = card => {
  if(!card || card.querySelectorAll('h2').length!==1) return null;
  const buttons=[...card.querySelectorAll('button,[role=button]')].filter(e=>
    visible(e)&&more.test(e.getAttribute('aria-label')||'')&&!e.closest('form,a,[contenteditable],.update-components-text'));
  return buttons.length===1 ? buttons[0] : null;
};
const promoted=card=>card.matches('[data-sponsored=true],[data-promoted=true]')||
  [...card.querySelectorAll('span,small,p')].some(e=>!e.childElementCount &&
    /^(promoted|sponsored|реклама|рекламная публикация)$/i.test(e.textContent.trim()));
"""

DOM = (
    "() => {"
    + _CARDS
    + r"""
const rows=cards.slice(0,60).map(card=>{
 if(promoted(card)) return {keys:[],text:''};
 const own=selector=>[...card.querySelectorAll(selector)].find(e=>visible(e)&&
   !e.closest('.feed-shared-update-v2__reshared-content,.update-components-mini-update-v2,[class*=comments-comment]'));
 const body=own('.feed-shared-update-v2__description,.update-components-text,.feed-shared-text,[data-test-id=main-feed-activity-card__commentary],[data-view-name=feed-commentary]');
 const actor=own('.update-components-actor,.feed-shared-actor,header,h2');
 const attrs=['data-urn','data-id','data-entity-urn','componentkey'];
 const keys=[];
 for(let el=actor||body||card;el&&card.contains(el);el=el.parentElement){
  for(const name of attrs)if(el.getAttribute(name)?.startsWith("urn:li:"))keys.push(el.getAttribute(name));
 }
 for(const link of card.querySelectorAll('a[href]')){
  if(visible(link)&&!link.closest('.feed-shared-update-v2__reshared-content,.update-components-mini-update-v2')&&
        (actor?.contains(link)||link.querySelector('time'))&&!body?.contains(link))keys.push(link.href);
 }
 const stamp=own('time[datetime],[data-published-at]');
 const time=stamp&&!body?.contains(stamp)?stamp.getAttribute('datetime')||stamp.getAttribute('data-published-at'):null;
 const more=body?.querySelector('button,.feed-shared-inline-show-more-text__see-more-less-toggle,[aria-expanded=false]');
 const collapsed=!!(more&&visible(more)&&!/show less|see less|свернуть/i.test(more.innerText));
 let text=body&&visible(body)?body.innerText.trim():'';
 if(text){
   // Preserve the job ID at its actual anchor, even if the visible label is abbreviated.
   let offset=0;
   for(const a of body.querySelectorAll('a[href]')){
     const label=a.innerText.trim();
     if(!label||!visible(a))continue;
     const at=text.indexOf(label,offset);
     if(at<0)continue;
     offset=at+label.length;
     const href=new URL(a.href,location.href);
     if(href.protocol!=='https:'||href.username||href.password)continue;
     const url=href.origin+href.pathname;
     if(!/^https:\/\/(?:(?:www\.)?linkedin\.com\/jobs\/view\/(?:[\w-]+-)?\d+|(?:[\w-]+\.)?(?:hh\.ru|headhunter\.ge)\/vacancy\/\d+)\/?$/.test(url))continue;
     text=text.slice(0,at)+url+text.slice(offset);
     offset=at+url.length;
   }
 }
 const reshared=card.querySelector(".feed-shared-update-v2__reshared-content [data-urn], .update-components-mini-update-v2[data-urn]");
 return {keys,text,collapsed,time,menu:!!trigger(card),original:reshared?.getAttribute("data-urn")};
});
const structured=[];
const meta=document.querySelector('meta[property="article:published_time"]');
const canonical=document.querySelector('link[rel=canonical]');
if(meta && canonical)structured.push([canonical.href,meta.content]);
for(const node of document.querySelectorAll('script[type="application/ld+json"]')){
 try{
 const entry=JSON.parse(node.textContent);
 if(typeof entry.url==='string' && typeof entry.datePublished==='string')
    structured.push([entry.url,entry.datePublished]);
 }catch{}
}
return {rows,shell,login,structured,
 empty:!!main&&/no results|nothing found|ничего не найдено|нет результатов/i.test(shell),
 unavailable:/post (?:is|was|has been) (?:unavailable|deleted|removed|no longer available)|this (?:post|content|page) (?:isn['’]t|is not|is no longer) available|post (?:you.re looking for )?doesn['’]t exist|page not found|публикация (?:больше )?(?:недоступна|не найдена|удалена)|страница не найдена/i.test(shell)};
}"""
)  # noqa: E501


# Fallback for heading-only result cards. Accept only the new platform Copy action.
# Never read the user's clipboard, request permissions or follow a post body link.
MENU = (
    "async rank => {"
    + _CARDS
    + r"""
const start=location.href;
const card=cards[rank-1], menu=trigger(card);
const wait=ms=>new Promise(resolve=>setTimeout(resolve,ms));
const unsafe=()=>location.href!==start || !document.hasFocus() || !card?.isConnected ||
  [...main.querySelectorAll(roots)].filter(e=>visible(e)&&!e.parentElement.closest(roots))[rank-1]!==card ||
  !!document.querySelector('input[type=password],iframe[src*=captcha],iframe[src*=challenge]') ||
  [...document.querySelectorAll('h1,h2,[role=alert],[role=dialog]')].some(e=>
    /captcha|verify you are human|commercial use limit|too many requests|account restricted|проверка безопасности|превышен лимит/i.test(e.innerText||''));
if(!menu || unsafe() || promoted(card) || menu.getAttribute('aria-expanded')==='true')return null;
const controls=()=>[...document.querySelectorAll('button,[role=button],[role=menuitem],a[href]')]
  .filter(e=>e.getClientRects().length && !e.closest('aside,nav,form,[hidden],[aria-hidden=true],[class*=msg-overlay]'));
const copy=/^(?:copy link to (?:this |the )?post|copy post link|с?копировать ссылку на (?:эту )?(?:публикацию|запись|пост))$/i;
const before=new Set(controls());
menu.click();
let actions=[];
for(let i=0; i<12 && !actions.length; i++){
  await wait(100);
  if(unsafe()) return null;
  actions=controls().filter(e=>!before.has(e) && [e.innerText,e.getAttribute('aria-label')].some(
    label=>label&&copy.test(label.trim().replace(/\s+/g,' '))));
}
if(actions.length!==1||unsafe()) return null;
const action=actions[0];
if(action.matches('a[href]')){
  const url=action.href;
  if(menu.getAttribute('aria-expanded')==='true')menu.click();
  return url;
}
if(action.closest('a,form,[contenteditable]'))return null;
const clipboard=navigator.clipboard;
if(typeof clipboard?.writeText!=='function')return null;
const previous=Object.getOwnPropertyDescriptor(clipboard,'writeText');
const found=new Set();
const capture=async value=>{
  if(typeof value!=='string')return;
  const links=value.match(/https:\/\/[^\s<>"“”]+/gi)||[];
  if(links.length===1)found.add(links[0]);
};
try {
  Object.defineProperty(clipboard,'writeText',{configurable:true,value:capture});
  action.click();
  for(let i=0; i<20 && !found.size && !unsafe(); i++)await wait(75);
} finally {
  if(clipboard.writeText===capture){
    if(previous)Object.defineProperty(clipboard,'writeText',previous);
    else delete clipboard.writeText;
  }
}
return !unsafe() && found.size===1 ? [...found][0] : null;
}"""
)  # noqa: E501
