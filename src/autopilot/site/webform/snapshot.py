"""Снимок интерактивных элементов страницы для LLM-агента.

Не HTML, а плоский список видимых полей и кнопок с подписями — так вход в LLM
остаётся в пределах нескольких тысяч токенов даже на жирной странице. Индекс `ref`
действителен ровно один шаг: массив пересобирается на каждом снимке.
"""
from __future__ import annotations

MAX_ELEMENTS = 60
MAX_LABEL = 120

COLLECT_JS = r"""()=>{
  const vis=(el)=>{ const r=el.getBoundingClientRect();
    const s=getComputedStyle(el);
    return r.width>0 && r.height>0 && s.visibility!=='hidden' && s.display!=='none'; };
  const label=(el)=>{
    if(el.id){ const l=document.querySelector(`label[for="${CSS.escape(el.id)}"]`);
      if(l && l.innerText.trim()) return l.innerText.trim(); }
    const aria=el.getAttribute('aria-label'); if(aria) return aria.trim();
    const ph=el.getAttribute('placeholder'); if(ph) return ph.trim();
    const own=(el.innerText||'').trim(); if(own) return own;
    let p=el.parentElement, hops=0;
    while(p && hops<3){ const t=(p.innerText||'').trim(); if(t) return t; p=p.parentElement; hops++; }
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
    if(t==='checkbox' || role==='checkbox') return 'checkbox';
    if(t==='radio' || role==='radio') return 'choice';
    return 'text';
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
              origin: el.tagName.toLowerCase()==='a' ? (el.href||'') : location.origin});
  }
  return out;
}"""


def trim(elements: list[dict]) -> list[dict]:
    """Обрезать сырой снимок до лимитов промпта: число элементов и длина подписи."""
    out = []
    for el in elements[:MAX_ELEMENTS]:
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
