// Тема для всех страниц: выбор человека в localStorage, иначе системная.
// Страницы в одном домене, поэтому кабинет и инструменты в iframe переключаются вместе.
(function(){
  var KEY='sm-theme',root=document.documentElement,mq=matchMedia('(prefers-color-scheme: dark)');
  function saved(){try{return localStorage.getItem(KEY)}catch(e){return null}}
  function apply(){var t=saved()||(mq.matches?'dark':'light');root.setAttribute('data-theme',t);document.dispatchEvent(new CustomEvent('sm-theme',{detail:t}))}
  apply();
  mq.addEventListener&&mq.addEventListener('change',apply);
  addEventListener('storage',function(e){if(e.key===KEY)apply()});
  window.smTheme={get:function(){return root.getAttribute('data-theme')},
    toggle:function(){var t=this.get()==='dark'?'light':'dark';try{localStorage.setItem(KEY,t)}catch(e){}apply()}};
  // ошибки, которые видит человек, и сбои скриптов уходят в журнал портала (видит суперадмин)
  window.smReport=function(msg,detail){try{fetch('/api/log/client',{method:'POST',credentials:'same-origin',headers:{'Content-Type':'application/json'},
    body:JSON.stringify({message:String(msg||'').slice(0,200),detail:String(detail||'').slice(0,2000),page:location.pathname+location.search+location.hash})})}catch(e){}};
  addEventListener('error',function(e){window.smReport('Сбой скрипта: '+e.message,(e.filename||'')+':'+(e.lineno||''))});
  addEventListener('unhandledrejection',function(e){var r=e.reason;window.smReport('Сбой скрипта: '+(r&&r.message||r))});
  window.smToggleHTML='<svg class="sun" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4"/></svg><svg class="moon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M21 12.8A9 9 0 1 1 11.2 3a7 7 0 0 0 9.8 9.8z"/></svg>';
  document.addEventListener('DOMContentLoaded',function(){document.querySelectorAll('.theme-toggle').forEach(function(b){
    if(!b.innerHTML.trim())b.innerHTML=window.smToggleHTML;b.setAttribute('aria-label','Сменить тему');b.onclick=function(){window.smTheme.toggle()}})});
})();
