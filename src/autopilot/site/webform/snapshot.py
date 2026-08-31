"""Снимок интерактивных элементов страницы для LLM-агента.

Не HTML, а плоский список видимых полей и кнопок с подписями — так вход в LLM
остаётся в пределах нескольких тысяч токенов даже на жирной странице. Индекс `ref`
действителен ровно один шаг: массив пересобирается на каждом снимке, а старые
метки `data-af-ref` стираются со ВСЕЙ страницы перед сбором — иначе спрятанный
(display:none, но живой в DOM) элемент с прошлого шага столкнётся по номеру с
новым, и локатор в actions.apply поймает два узла вместо одного.

Про ссылки: у `<a>` поле `href` — адрес перехода, у остальных элементов оно
пустое. Решение «уводит ли клик на чужой хост» считается прямо в странице
(`foreign`), по ЖИВОМУ location, а не по зафиксированному в начале прогона
origin: иначе редирект на сторонний ATS (Greenhouse/Lever) навсегда запрещал бы
любую кнопку настоящей формы.
"""
from __future__ import annotations

MAX_ELEMENTS = 60
MAX_LABEL = 120

COLLECT_JS = r"""()=>{
  for(const el of document.querySelectorAll('[data-af-ref]')) el.removeAttribute('data-af-ref');
  const MAXL=120;
  const vis=(el)=>{ const r=el.getBoundingClientRect();
    const s=getComputedStyle(el);
    return r.width>0 && r.height>0 && s.visibility!=='hidden' && s.display!=='none'; };
  const near=(el)=>{
    let node=el, hops=0;
    while(node && hops<3){
      let sib=node.previousElementSibling;
      while(sib){ const t=(sib.innerText||'').trim();
        if(t && t.length<=MAXL) return t; sib=sib.previousElementSibling; }
      node=node.parentElement; hops++;
    }
    return '';
  };
  const ownText=(p)=>[...p.childNodes].filter(n=>n.nodeType===3)
    .map(n=>(n.textContent||'').trim()).filter(Boolean).join(' ').trim();
  const label=(el)=>{
    if(el.id){ const l=document.querySelector(`label[for="${CSS.escape(el.id)}"]`);
      if(l && l.innerText.trim()) return l.innerText.trim(); }
    const aria=el.getAttribute('aria-label'); if(aria) return aria.trim();
    const ph=el.getAttribute('placeholder'); if(ph) return ph.trim();
    const own=(el.innerText||'').trim(); if(own) return own;
    const before=near(el); if(before) return before;
    let p=el.parentElement, hops=0;
    while(p && hops<3){ const t=ownText(p); if(t && t.length<=MAXL) return t;
      p=p.parentElement; hops++; }
    return (el.getAttribute('name')||'').trim();
  };
  const kindOf=(el)=>{
    const tag=el.tagName.toLowerCase();
    if(tag==='select') return 'select';
    if(tag==='textarea') return 'text';
    const role=el.getAttribute('role');
    const t=(el.type||'text').toLowerCase();
    if(tag==='button' || role==='button' || t==='submit' || t==='button' || t==='reset') return 'button';
    if(tag==='a') return 'button';
    if(t==='file') return 'file';
    if(t==='password') return 'password';
    if(t==='checkbox' || role==='checkbox') return 'checkbox';
    if(t==='radio' || role==='radio') return 'choice';
    return 'text';
  };
  const foreign=(el)=>{
    if(el.tagName.toLowerCase()!=='a') return false;
    try{ const u=new URL(el.href||'', location.href);
      if(u.protocol!=='http:' && u.protocol!=='https:') return false;
      return u.host!==location.host; }
    catch(e){ return false; }
  };
  const sel="input,textarea,select,button,a,[role=button],[role=checkbox],[role=radio]";
  const out=[];
  for(const el of document.querySelectorAll(sel)){
    if(!vis(el)) continue;
    if(el.type==='hidden') continue;
    const kind=kindOf(el);
    let options=[];
    if(kind==='select') options=[...el.options].map(o=>(o.text||'').trim()).filter(Boolean);
    el.setAttribute('data-af-ref', String(out.length));
    out.push({ref: out.length, kind: kind, label: label(el), options: options,
              required: !!el.required || el.getAttribute('aria-required')==='true',
              value: (el.value||'').toString().slice(0,80),
              href: el.tagName.toLowerCase()==='a' ? (el.href||'') : '',
              foreign: foreign(el)});
  }
  return out;
}"""


FIELD_KINDS = ("text", "choice", "select", "checkbox", "file")


def has_fields(elements: list[dict]) -> bool:
    """На снимке есть хоть одно поле для ввода (а не только кнопки и ссылки)."""
    return any(el.get("kind") in FIELD_KINDS for el in elements)


def _priority(elements: list[dict]) -> list[dict]:
    """Порядок выживания при обрезке: поля → элементы фрейма с формой → остальное.

    Карьерный лендинг даёт полсотни ссылок меню и футера ДО самой анкеты (она
    часто ещё и в iframe). Слепая обрезка первых MAX_ELEMENTS оставляла агенту
    одно меню: ни полей, ни кнопки отправки."""
    form_frames = {el.get("frame") for el in elements if el.get("kind") in FIELD_KINDS}
    tiers: list[list[dict]] = [[], [], []]
    for el in elements:
        if el.get("kind") in FIELD_KINDS:
            tiers[0].append(el)
        elif el.get("frame") in form_frames:
            tiers[1].append(el)
        else:
            tiers[2].append(el)
    return tiers[0] + tiers[1] + tiers[2]


def trim(elements: list[dict]) -> list[dict]:
    """Обрезать сырой снимок до лимитов промпта: число элементов и длина подписи."""
    picked = elements
    if len(elements) > MAX_ELEMENTS:
        picked = sorted(_priority(elements)[:MAX_ELEMENTS], key=lambda el: el["ref"])
    out = []
    for el in picked[:MAX_ELEMENTS]:
        item = dict(el)
        item["label"] = (item.get("label") or "")[:MAX_LABEL]
        out.append(item)
    return out


def render(elements: list[dict]) -> str:
    """Список элементов в компактный текст для промпта LLM."""
    lines = []
    for el in elements:
        parts = [f"{el['ref']}: [{el['kind']}] {el['label']}"]
        if el.get("options"):
            parts.append("варианты: " + " | ".join(el["options"]))
        if el.get("required"):
            parts.append("обязательное")
        if el.get("value"):
            parts.append(f"уже введено: {el['value']}")
        lines.append("; ".join(parts))
    return "\n".join(lines)
