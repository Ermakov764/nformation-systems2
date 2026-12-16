const $=id=>document.getElementById(id);
let currentRole='', incidentData=[];
const role=()=>currentRole;
const labels={
  'новый':'Новый','в_работе':'В работе','нужен_разбор':'Нужен разбор','закрыт':'Закрыт','ложная_тревога':'Ложная тревога',
  'не_требуется':'Не требуется','отправлено':'Отправлено','принято':'Принято','повтор':'Повтор','эскалация':'Эскалация','отказ':'Ошибка доставки',
  duty:'Дежурный',senior:'Старший смены',operator:'Оператор реестра',admin:'Администратор'
};
const hints={
  duty:'Регистрирует инциденты, меняет статус и сдаёт смену.',
  senior:'Ведёт карточки, принимает сдачу, читает очередь и сводку.',
  operator:'Подтверждает приём карточек в реестре.',
  admin:'Ведёт пользователей, справочники и параметры правил.'
};
const levelTitle={L1:'Низкий, карточка остаётся на стенде',L2:'Нужна отправка в реестр',L3:'Срочная отправка в реестр',L4:'Критический, падение нескольких сервисов'};
const label=value=>labels[value]||value||'—';
const homes={operator:'registrySection',admin:'adminSection'};
const titles={incidentSection:'Инциденты',creation:'Новый инцидент',registrySection:'Реестр',notificationSection:'Уведомления',handoverSection:'Смена',summarySection:'Сводка',adminSection:'Настройки'};
let currentSection='incidentSection';

function fail(error){$('message').className='';$('message').textContent=error.message||String(error)}
function ok(text){$('message').className='success';$('message').textContent=text}
async function api(path,method='GET',body){
  const headers={'X-Requested-By':'stend-ui'};
  if(body) headers['Content-Type']='application/json';
  const response=await fetch('/api/v1'+path,{method,headers,body:body?JSON.stringify(body):undefined});
  const payload=await response.json();
  if(!response.ok) throw Error(payload.detail?.error||payload.detail||'Ошибка запроса');
  return payload.data;
}
function when(value){
  if(!value) return '—';
  const date=new Date(value);
  if(Number.isNaN(date.getTime())) return String(value);
  return date.toLocaleString('ru-RU',{day:'2-digit',month:'short',hour:'2-digit',minute:'2-digit'});
}
function cell(row,value){const td=document.createElement('td');td.textContent=value??'—';row.append(td);return td}
function table(container,headers,rows,render){
  container.replaceChildren();
  if(!rows.length){container.append(Object.assign(document.createElement('div'),{className:'empty',textContent:'Нет записей'}));return}
  const tableEl=document.createElement('table'), head=tableEl.createTHead().insertRow();
  headers.forEach(title=>{const th=document.createElement('th');th.textContent=title;head.append(th)});
  const body=tableEl.createTBody();
  rows.forEach(row=>render(body.insertRow(),row));
  container.append(tableEl);
}
function action(parent,title,fn,primary){
  const button=document.createElement('button');
  button.textContent=title;
  if(!primary) button.className='secondary';
  button.onclick=async()=>{try{button.disabled=true;await fn();await refresh()}catch(error){fail(error)}finally{button.disabled=false}};
  parent.append(button);
  return button;
}
function element(tag,className,text){const el=document.createElement(tag);if(className)el.className=className;if(text!==undefined)el.textContent=text;return el}
function ask(title,fieldLabel,value='',options){
  return new Promise(resolve=>{
    $('dialogTitle').textContent=title;
    $('dialogText').hidden=true;
    $('dialogField').hidden=false;
    $('dialogLabel').textContent=fieldLabel;
    const input=$('dialogInput'), select=$('dialogSelect');
    input.hidden=Boolean(options);
    select.hidden=!options;
    if(options){
      select.replaceChildren();
      options.forEach(([code,title])=>{const option=document.createElement('option');option.value=code;option.textContent=title;select.append(option)});
      select.value=value||options[0][0];
    }else input.value=value??'';
    $('dialogCancel').hidden=false;
    $('dialogOk').textContent='Сохранить';
    const finish=result=>{$('dialog').close();$('dialogForm').onsubmit=null;resolve(result)};
    $('dialogForm').onsubmit=event=>{event.preventDefault();finish(options?select.value:input.value)};
    $('dialogCancel').onclick=()=>finish(null);
    $('dialog').showModal();
    (options?select:input).focus();
  });
}
function tell(title,text){
  $('dialogTitle').textContent=title;
  $('dialogText').hidden=false;
  $('dialogText').textContent=text;
  $('dialogField').hidden=true;
  $('dialogCancel').hidden=true;
  $('dialogOk').textContent='Закрыть';
  $('dialogForm').onsubmit=event=>{event.preventDefault();$('dialog').close()};
  $('dialog').showModal();
}
function markNav(id){
  document.querySelectorAll('#navigation a').forEach(link=>{
    const active=link.getAttribute('href')==='#'+id;
    if(active) link.setAttribute('aria-current','page'); else link.removeAttribute('aria-current');
  });
}
function renderIncidents(){
  const query=$('incidentSearch').value.trim().toLocaleLowerCase('ru');
  const status=$('incidentStatus').value, level=$('incidentLevel').value;
  const rows=incidentData.filter(item=>
    (!status||item.status===status)&&(!level||item.level===level)&&
    (!query||[item.id,item.service_title,item.type_title,item.description].some(value=>String(value||'').toLocaleLowerCase('ru').includes(query)))
  ).sort((a,b)=>b.id-a.id);
  $('incidentCount').textContent=`Показано ${rows.length} из ${incidentData.length}`;
  const list=$('incidents');
  list.replaceChildren();
  if(!rows.length){list.append(element('div','empty','Инциденты не найдены. Измените условия поиска.'));return}
  rows.forEach(item=>{
    const card=element('details','incident-card level-'+item.level);
    const main=element('summary','incident-main');
    main.append(element('span','incident-id','#'+item.id));
    const name=element('div');
    name.append(element('div','incident-name',item.service_title),element('div','incident-type',item.type_title));
    main.append(name);
    const description=element('div','incident-description',item.description);
    const meta=[item.opened_at?when(item.opened_at):'', item.author?item.author:'', item.assignee?'Ответственный: '+item.assignee:''].filter(Boolean).join(' · ');
    if(meta) description.append(element('div','incident-meta',meta));
    main.append(description);
    const badges=element('div','badges');
    const levelBadge=element('span','badge level-'+item.level,item.level);
    levelBadge.title=levelTitle[item.level]||item.level;
    const deliveryClass=item.delivery_state==='принято'?'accepted':item.delivery_state==='эскалация'?'escalated':item.delivery_state==='отправлено'||item.delivery_state==='повтор'?'info':'';
    badges.append(levelBadge,element('span','badge',label(item.status)),element('span','badge '+deliveryClass,label(item.delivery_state)));
    const opener=element('span','incident-open','▾');
    opener.setAttribute('aria-hidden','true');
    main.append(badges,opener);
    card.append(main);
    const box=element('div','incident-actions');
    box.append(element('span','actions-label','Действия с инцидентом'));
    action(box,'Комментарии',async()=>{
      const comments=await api('/incidents/'+item.id+'/comments');
      tell('Комментарии к #'+item.id, comments.map(comment=>when(comment.created_at)+' — '+comment.author+': '+comment.text).join('\n')||'Комментариев нет');
    });
    if(!['duty','senior'].includes(role())) box.append(element('span','incident-meta','Менять карточку могут дежурный и старший'));
    if(['duty','senior'].includes(role())){
      if(item.level!=='L1'&&item.delivery_state!=='принято'){
        action(box,'Отправить повторно',()=>api('/incidents/'+item.id+'/send','POST'));
        if(item.delivery_state!=='эскалация') action(box,'Эскалировать',()=>api('/incidents/'+item.id+'/escalate','POST'));
      }
      action(box,'Комментарий',async()=>{
        const text=await ask('Комментарий к #'+item.id,'Текст');
        if(text&&text.trim()) await api('/incidents/'+item.id+'/comments','POST',{text:text.trim()});
      });
      action(box,'Ответственный',async()=>{
        const name=await ask('Ответственный','Фамилия или смена',item.assignee||'');
        if(name!==null) await api('/incidents/'+item.id+'/assignee','POST',{assignee:name});
      });
      const statusSelect=element('select');
      statusSelect.setAttribute('aria-label','Новый статус');
      for(const value of ['новый','в_работе','нужен_разбор','закрыт','ложная_тревога']){
        const option=element('option','',label(value)); option.value=value; statusSelect.append(option);
      }
      statusSelect.value=item.status; box.append(statusSelect);
      action(box,'Статус',()=>api('/incidents/'+item.id,'PATCH',{status:statusSelect.value}));
      const levelSelect=element('select');
      levelSelect.setAttribute('aria-label','Новый уровень');
      ['L1','L2','L3','L4'].forEach(value=>{const option=element('option','',value);option.value=value;levelSelect.append(option)});
      levelSelect.value=item.level; box.append(levelSelect);
      action(box,'Уровень',()=>api('/incidents/'+item.id+'/level','POST',{level:levelSelect.value}));
    }
    card.append(box); list.append(card);
  });
}
['incidentSearch','incidentStatus','incidentLevel'].forEach(id=>$(id).addEventListener('input',renderIncidents));
function allowedSection(id, current){
  return ({
    creation:['duty','senior'].includes(current),
    incidentSection:['duty','senior'].includes(current),
    registrySection:current==='operator',
    notificationSection:true,
    handoverSection:['duty','senior'].includes(current),
    summarySection:current==='senior',
    adminSection:current==='admin',
  })[id]===true;
}
function showOnly(current){
  if(!allowedSection(currentSection, current)) currentSection=homes[current]||'incidentSection';
  document.querySelectorAll('#shell section').forEach(section=>{section.hidden=section.id!==currentSection});
  document.querySelectorAll('#navigation a').forEach(link=>{link.hidden=!allowedSection(link.getAttribute('href').slice(1), current)});
  markNav(currentSection);
  $('pageTitle').textContent=titles[currentSection]||'Рабочий стол';
  const leads={
    incidentSection:'Откройте карточку, чтобы сменить статус, уровень или написать комментарий.',
    creation:'Сервис и тип из справочника. Уровень карточки возьмётся из типа.',
    registrySection:'Сначала карточки без приёма. Подтверждение останавливает повтор и эскалацию.',
    notificationSection:'Непрочитанные выделены. Число в меню с ними совпадает.',
    handoverSection:current==='senior'?'Примите сдачу, когда открытые карточки переданы следующей смене.':'Сформируйте сдачу: в неё войдут только незакрытые инциденты.',
    summarySection:'Цифры за выбранные даты. Журналы вызовов и действий ниже.',
    adminSection:'N и окно считают накопление. T1 повторяет отправку, T2 эскалирует.',
  };
  $('pageLead').textContent=leads[currentSection]||hints[current]||'';
  if($('registryLead')) $('registryLead').textContent='Подтвердите приём. L1 в эту очередь не попадает.';
}
document.querySelectorAll('#navigation a').forEach(link=>link.addEventListener('click',event=>{
  event.preventDefault();
  currentSection=link.getAttribute('href').slice(1);
  showOnly(role());
}));

function renderNotes(items){
  const box=$('notifications');
  box.replaceChildren();
  if(!items.length){box.append(element('div','empty','Для этой роли уведомлений нет.'));return}
  items.forEach(item=>{
    const card=element('article','note'+(item.read_at?'':' unread'));
    card.append(element('div','note-text',item.message||'Уведомление'));
    card.append(element('div','note-meta',[when(item.created_at), item.incident_id?'Инцидент #'+item.incident_id:'', item.read_at?'Прочитано':''].filter(Boolean).join(' · ')));
    if(!item.read_at) action(card,'Прочитать',()=>api('/notifications/'+item.id+'/read','POST'),true);
    box.append(card);
  });
}
function renderHandovers(items, current){
  const box=$('handovers');
  box.replaceChildren();
  if(!items.length){box.append(element('div','empty','Сдач ещё нет. Сформируйте первую, когда открытые карточки нужно передать.'));return}
  items.forEach(item=>{
    const card=element('article','handover-card');
    const head=element('div','handover-head');
    head.append(element('h3','','Сдача #'+item.id), element('span','badge '+(item.accepted_at?'accepted':''), item.accepted_at?'Принял: '+item.accepted_by:'Ожидает'));
    card.append(head);
    card.append(element('div','note-meta',when(item.created_at)+(item.author?' · '+item.author:'')));
    if(item.note) card.append(element('div','handover-note',item.note));
    const list=element('ul','handover-list');
    (item.incidents||[]).forEach(incident=>{
      const line=element('li','','№'+incident.id+': '+incident.level+', '+label(incident.status)+', '+label(incident.delivery_state));
      list.append(line);
    });
    if(!(item.incidents||[]).length) list.append(element('li','','Открытых инцидентов не было'));
    card.append(list);
    if(current==='senior'&&!item.accepted_at){
      const actions=element('div','actions');
      action(actions,'Принять сдачу',()=>api('/handovers/'+item.id+'/accept','POST'),true);
      card.append(actions);
    }
    box.append(card);
  });
}
function renderRegistry(cards, current){
  const box=$('registry');
  box.replaceChildren();
  const rank={L4:0,L3:1,L2:2,L1:3};
  const rows=[...cards].sort((a,b)=>(a.ack_status==='принято')-(b.ack_status==='принято')||(rank[a.level]??9)-(rank[b.level]??9));
  const waiting=rows.filter(card=>card.ack_status!=='принято').length;
  $('registryCount').textContent=rows.length?`Ждут приёма: ${waiting}`:'Пусто';
  if(!rows.length){box.append(element('div','empty','В очереди нет карточек. L1 остаётся на стенде и сюда не попадает.'));return}
  rows.forEach(card=>{
    const article=element('article','queue-card level-'+card.level+(card.ack_status==='принято'?' done':''));
    const body=element('div');
    const title=element('div','queue-title');
    title.append(element('h3','',card.service_title||'Карточка'), element('span','badge level-'+card.level,card.level));
    body.append(title);
    body.append(element('div','incident-description',card.description||''));
    body.append(element('div','note-meta','Инцидент #'+(card.incident_id??'—')+' · '+label(card.ack_status)));
    article.append(body);
    if(current==='operator'&&card.ack_status!=='принято') action(article,'Подтвердить приём',()=>api('/registry/cards/'+card.id+'/ack','POST'),true);
    box.append(article);
  });
}
async function refresh(){
  try{
    $('message').textContent='';$('message').className='';
    const current=role();
    $('shell').hidden=false;
    showOnly(current);
    if(['duty','senior'].includes(current)){
      const [services,types,incidents]=await Promise.all([api('/services'),api('/incident-types'),api('/incidents')]);
      for(const [id,items] of [['service',services],['type',types]]){
        const select=$(id), previous=select.value;
        select.replaceChildren();
        items.forEach(item=>{const option=document.createElement('option');option.value=item.code;option.textContent=item.title+(item.default_level?' ('+item.default_level+')':'');select.append(option)});
        if([...select.options].some(option=>option.value===previous)) select.value=previous;
      }
      incidentData=incidents; renderIncidents();
    }
    showOnly(current);
    if(current==='admin'){
      const rules=await api('/rules');
      $('ruleN').value=rules.n;$('ruleT').value=rules.t_minutes;$('ruleT1').value=rules.t1_minutes;$('ruleT2').value=rules.t2_minutes;$('ruleEnabled').checked=rules.webhook_enabled;
      const users=await api('/accounts');
      table($('accounts'),['Логин','Роль','Доступ','Действия'],users,(tr,user)=>{
        cell(tr,user.username);cell(tr,label(user.role));cell(tr,user.active?'Включён':'Отключён');
        const actions=cell(tr,'');
        action(actions,user.active?'Отключить':'Включить',()=>api('/accounts/'+encodeURIComponent(user.username),'PATCH',{active:!user.active}));
        action(actions,'Пароль',async()=>{const password=await ask('Новый пароль','Не менее 12 символов');if(password!==null) await api('/accounts/'+encodeURIComponent(user.username),'PATCH',{password})});
        action(actions,'Роль',async()=>{const next=await ask('Роль пользователя','Новая роль',user.role,[['duty','Дежурный'],['senior','Старший'],['operator','Оператор'],['admin','Администратор']]);if(next!==null) await api('/accounts/'+encodeURIComponent(user.username),'PATCH',{role:next})});
      });
    }
    const notifications=await api('/notifications');
    const unread=notifications.filter(item=>!item.read_at).length;
    $('noteCount').textContent=unread?String(unread):'';
    $('noteCount').hidden=!unread;
    renderNotes(notifications);
    if(['duty','senior'].includes(current)) renderHandovers(await api('/handovers'), current);
    if(current==='operator'){
      let cards=await api('/registry/queue');
      if($('registryLevel').value) cards=cards.filter(card=>card.level===$('registryLevel').value);
      renderRegistry(cards, current);
    }
    if(current==='senior'){
      await showReport();
      const calls=await api('/external-calls');
      table($('externalCalls'),['Время','Инцидент','Адрес','HTTP','Результат'],calls,(tr,call)=>{cell(tr,when(call.happened_at));cell(tr,call.incident_id);cell(tr,call.url);cell(tr,call.http_status);cell(tr,call.result)});
      const logs=await api('/logs');
      table($('actionLogs'),['Время','Кто','Действие','Инцидент','Подробности'],logs,(tr,entry)=>{cell(tr,when(entry.happened_at));cell(tr,entry.actor);cell(tr,label(entry.action));cell(tr,entry.incident_id);cell(tr,entry.detail)});
    }
  }catch(error){fail(error)}
}
async function showReport(){
  const query=new URLSearchParams();
  if($('reportStart').value) query.set('start',$('reportStart').value+'T00:00:00Z');
  if($('reportEnd').value) query.set('end',$('reportEnd').value+'T23:59:59Z');
  const report=await api('/audit/report?'+query);
  $('summary').textContent=JSON.stringify(report,null,2);
  const cards=[
    ['Инциденты',report.total],
    ['В реестре',report.routed],
    ['Принято',report.accepted],
    ['Без приёма',report.without_ack],
    ['Эскалации',report.escalation],
    ['Накопление',report.accumulation],
  ];
  const box=$('summaryCards');
  box.replaceChildren();
  cards.forEach(([name,value])=>{const card=element('div','stat');card.append(element('strong','',String(value??0)),element('span','',name));box.append(card)});
  const levels=Object.entries(report.by_level||{}).map(([level,count])=>level+' — '+count).join(' · ');
  const note=element('p','section-lead',levels||'За период инцидентов нет');
  note.style.gridColumn='1 / -1';
  box.append(note);
  return report;
}
function bind(form,fn){form.onsubmit=async event=>{event.preventDefault();try{await fn()}catch(error){fail(error)}}}
bind($('reportForm'),showReport);
bind($('serviceForm'),async()=>{await api('/services','PUT',{code:$('serviceCode').value,title:$('serviceTitle').value});ok('Сервис сохранён.');await refresh()});
bind($('typeForm'),async()=>{await api('/incident-types','PUT',{code:$('typeCode').value,title:$('typeTitle').value,default_level:$('typeLevel').value});ok('Тип сохранён.');await refresh()});
bind($('accountForm'),async()=>{await api('/accounts','POST',{username:$('newUsername').value,role:$('newRole').value,password:$('newPassword').value});$('newUsername').value='';$('newPassword').value='';ok('Пользователь добавлен.');await refresh()});
bind($('ruleForm'),async()=>{await api('/rules','PUT',{n:Number($('ruleN').value),t_minutes:Number($('ruleT').value),t1_minutes:Number($('ruleT1').value),t2_minutes:Number($('ruleT2').value),webhook_enabled:$('ruleEnabled').checked});ok('Параметры правил сохранены.');await refresh()});
bind($('handoverForm'),async()=>{await api('/handovers','POST',{note:$('handoverNote').value});$('handoverNote').value='';ok('Сдача смены сформирована.');await refresh()});
bind($('create'),async()=>{
  await api('/incidents','POST',{service_code:$('service').value,type_code:$('type').value,description:$('description').value,author:role()});
  $('description').value='';$('incidentSearch').value='';$('incidentStatus').value='';$('incidentLevel').value='';
  currentSection='incidentSection';
  await refresh();ok('Инцидент зарегистрирован и добавлен в список.');
});
$('refresh').onclick=refresh;
$('registryLevel').onchange=refresh;
$('downloadReport').onclick=async()=>{
  try{
    const data=await showReport();
    const link=document.createElement('a');
    const url=URL.createObjectURL(new Blob([JSON.stringify(data,null,2)],{type:'application/json'}));
    link.href=url;link.download='report.json';link.click();URL.revokeObjectURL(url);
  }catch(error){fail(error)}
};
document.querySelectorAll('[data-user]').forEach(button=>button.onclick=()=>{
  $('loginRole').value=button.dataset.user;
  document.querySelectorAll('[data-user]').forEach(item=>item.setAttribute('aria-pressed',item===button?'true':'false'));
  $('password').focus();
});
async function start(){
  const response=await fetch('/auth/me');
  if(response.ok){
    const user=await response.json();
    currentRole=user.role;
    $('loginSection').hidden=true;
    $('currentUser').textContent=user.username;
    $('roleHint').textContent=label(user.role);
    currentSection=homes[currentRole]||'incidentSection';
    await refresh();
  }else{
    currentRole='';
    $('shell').hidden=true;
    $('loginSection').hidden=false;
  }
}
$('loginForm').onsubmit=async event=>{
  event.preventDefault();
  const response=await fetch('/auth/login',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({role:$('loginRole').value,password:$('password').value})});
  $('password').value='';
  if(!response.ok){fail(Error('Не удалось войти. Проверьте учётную запись и пароль.'));return}
  await start();
};
$('logout').onclick=async()=>{await fetch('/auth/logout',{method:'POST'});await start()};
start();
