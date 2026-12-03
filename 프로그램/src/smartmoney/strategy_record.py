"""Build the strategy summary and searchable source records as HTML."""

from __future__ import annotations

import html
import json
import re
from pathlib import Path

from smartmoney.paths import export_dir


def _inline(text: str) -> str:
    text = html.escape(text)
    text = re.sub(r"`([^`]*)`", r"<code>\1</code>", text)
    return re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", text)


def _cells(line: str) -> list[str]:
    return [cell.strip() for cell in re.split(r"(?<!\\)\|", line.strip())[1:-1]]


def build() -> Path:
    root = Path(__file__).resolve().parents[2]
    summary_file = root / "기록" / "전략요약.json"
    sources = [root / "전략기록.md", root / "기록" / "검증기록" / "README.md"]
    sources = [source for source in sources if source.is_file()]
    has_summary = summary_file.is_file()
    if not has_summary and not sources:
        raise FileNotFoundError(
            "전략 기록 원본 문서를 찾을 수 없습니다. '전략요약.json', "
            "'전략기록.md' 또는 '기록/검증기록/README.md'를 확인하세요."
        )

    summary_data = None
    if has_summary:
        summary_data = json.loads(summary_file.read_text(encoding="utf-8-sig"))
    body: list[str] = []
    nav: list[str] = []
    section_number = 0
    for source in sources:
        lines = source.read_text(encoding="utf-8-sig").splitlines()
        body.append(f"<h1>{html.escape(source.relative_to(root).as_posix())}</h1>")
        index, opened = 0, False
        while index < len(lines):
            line = lines[index].strip()
            if line.startswith("## "):
                if opened:
                    body.append("</section>")
                section_number += 1
                opened = True
                nav.append(f'<a href="#s{section_number}">{_inline(line[3:])}</a>')
                body.append(f'<section id="s{section_number}"><h2>{_inline(line[3:])}</h2>')
            elif line.startswith("|"):
                header = _cells(line)
                body.append('<div class="w"><table><tr>' + "".join(f"<th>{_inline(cell)}</th>" for cell in header) + "</tr>")
                index += 2
                while index < len(lines) and lines[index].strip().startswith("|"):
                    row = _cells(lines[index])
                    body.append('<tr class="item">' + "".join(f"<td>{_inline(cell)}</td>" for cell in row) + "</tr>")
                    index += 1
                body.append("</table></div>")
                continue
            elif line and not line.startswith("#"):
                body.append(f'<p class="item">{_inline(line.lstrip("- "))}</p>')
            index += 1
        if opened:
            body.append("</section>")

    summary_json = "null"
    if summary_data is not None:
        # Escaping '<' also neutralizes closing-script sequences in any input string.
        summary_json = json.dumps(summary_data, ensure_ascii=False).replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    summary_markup = '<div id="summary"></div>' if has_summary else ""
    details_markup = (
        '<details id="records" open><summary>전체 표와 상세 기록</summary>'
        '<div class="records-content"><header><input id="q" placeholder="검색: v9, 수급, 불채택, PBR …"> '
        '<span id="c"></span><br>__BUTTONS__<br><nav>__NAV__</nav></header>'
        '<p><b>주의:</b> 시험마다 기준선이 다릅니다. 다른 표·다른 날짜의 숫자는 바로 비교하지 마세요. '
        '[전략 기록] 버튼을 누를 때마다 원본 문서로 새로 만듭니다.</p>__BODY__</div></details>'
    ) if sources else ""
    if has_summary and sources:
        details_markup = details_markup.replace('id="records" open', 'id="records"')

    page = """<!doctype html><html lang="ko"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>전략 기록</title><style>
body{font:15px/1.55 'Malgun Gothic',sans-serif;background:#f5f6f8;color:#1d2330;margin:0;padding:20px 16px 48px}
main{max-width:820px;margin:0 auto}
h1{font-size:22px;margin:0 0 14px}h2{font-size:17px;margin:30px 0 10px}
.box{background:#fff;border-radius:12px;padding:16px 18px;box-shadow:0 1px 3px #0001}
.nums{display:flex;flex-wrap:wrap;gap:10px;margin-top:12px}
.nums div{flex:1 1 160px;background:#f1f4f9;border-radius:8px;padding:10px 12px}
.nums b{display:block;font-size:22px}.small{font-size:13px;color:#667}
.row{display:grid;grid-template-columns:110px 1fr 64px 96px;gap:10px;align-items:center;margin:7px 0;font-size:14px}
.bar{height:16px;background:#b6bfce;border-radius:4px}.me .bar{background:#2563eb}.me{font-weight:bold}.num{text-align:right}
button{font:14px 'Malgun Gothic',sans-serif;border:1px solid #ccd;background:#fff;border-radius:20px;padding:5px 14px;margin:0 4px 6px 0;cursor:pointer}
#summary-filters button.on{background:#1d2330;color:#fff}
.summary-item{display:flex;gap:12px;padding:10px 0;border-top:1px solid #eef}.summary-item:first-of-type{border-top:0}
.tag{flex:0 0 58px;height:24px;line-height:24px;text-align:center;border-radius:6px;font-size:12px;font-weight:bold}
.yes{background:#dcfce7;color:#166534}.no{background:#fee2e2;color:#991b1b}.hold{background:#fef3c7;color:#92400e}
.summary-item b{display:block}
details{margin:34px 0 0;background:#fff;border-radius:10px;padding:12px 16px;box-shadow:0 1px 3px #0001}
details>summary{font-weight:bold;cursor:pointer} .records-content{padding-top:8px}
.records-content header{position:sticky;top:0;background:#fff;padding:10px 0;border-bottom:1px solid #ccc;z-index:2}
.records-content input{font-size:15px;padding:6px 10px;width:min(360px,100%);box-sizing:border-box}
.records-content button{font-size:13px;margin:4px 2px 0 0;padding:4px 10px}
.records-content nav a{display:inline-block;margin:6px 12px 0 0;font-size:12px;color:#0b57d0}
.records-content h1{font-size:15px;color:#666;margin-top:32px}.records-content h2{font-size:17px;scroll-margin-top:140px}
.w{overflow-x:auto}table{border-collapse:collapse;width:100%;min-width:640px}
th,td{border:1px solid #ddd;padding:6px 8px;text-align:left;vertical-align:top}th{background:#f1f3f4}
code{background:#f4f4f4;font-size:12px;word-break:break-all}
</style></head><body><main>__SUMMARY____DETAILS__</main>
<script>
const data=__DATA__;
if(data){
 const root=document.getElementById('summary');
 const node=(tag,text,parent,cls='')=>{const e=document.createElement(tag);if(text!==undefined)e.textContent=String(text);if(cls)e.className=cls;if(parent)parent.append(e);return e};
 const heading=(text,parent)=>node('h2',text,parent);
 const box=parent=>node('div',undefined,parent,'box');
 const current=box(root);node('b',data.current.title,current).style.fontSize='18px';node('div',data.current.desc,current);
 const nums=node('div',undefined,current,'nums');data.current.numbers.forEach(([v,label,note])=>{const card=node('div',undefined,nums);node('b',v,card);card.append(document.createTextNode(label));node('br',undefined,card);node('span',note,card,'small')});
 heading(data.compare.title,root);node('span',`(${data.compare.basis})`,root.lastElementChild,'small');const chart=box(root);
 const max=Math.max(...data.compare.bars.map(row=>Number(row[1])));
 data.compare.bars.forEach(([name,value,drawdown])=>{const row=node('div',undefined,chart,'row'+(name===data.compare.current?' me':''));node('span',name,row);const track=node('span',undefined,row);const bar=node('div',undefined,track,'bar');bar.style.width=`${Number(value)/max*100}%`;node('span',value,row,'num');node('span',drawdown,row,'num small')});
 node('div',data.compare.note,root,'small');heading('무엇을 시험했나',root);
 const filters=node('div',undefined,root);filters.id='summary-filters';const list=node('div',undefined,root);const labels={'채택':'채택','보류':'보류','버림':'버림'};
 function show(filter=''){list.replaceChildren();data.groups.forEach(group=>{const items=group.items.filter(item=>!filter||item[0]===filter);if(!items.length)return;heading(group.title,list);const card=box(list);items.forEach(([status,title,reason])=>{const item=node('div',undefined,card,'summary-item');node('span',labels[status],item,'tag '+({'채택':'yes','보류':'hold','버림':'no'}[status]));const text=node('span',undefined,item);node('b',title,text);node('span',reason,text,'small')})})}
 [['','전체'],['채택','채택'],['보류','보류·진행'],['버림','버림']].forEach(([value,label],i)=>{const b=node('button',label,filters);if(!i)b.classList.add('on');b.type='button';b.onclick=()=>{filters.querySelectorAll('button').forEach(x=>x.classList.toggle('on',x===b));show(value)}});show();
}
const q=document.getElementById('q');if(q){
 function run(mode=''){const k=q.value.trim().toLowerCase();let n=0;document.querySelectorAll('#records .item').forEach(e=>{const text=e.textContent.toLowerCase();const accepted=mode!=='accepted'||(/채택/.test(text)&&!/(불채택|미채택)/.test(text));const ok=(!k||text.includes(k))&&accepted;e.hidden=!ok;if(ok)n++});document.querySelectorAll('#records .w').forEach(w=>w.hidden=!w.querySelector('.item:not([hidden])'));document.querySelectorAll('#records section').forEach(s=>s.hidden=!s.querySelector('.item:not([hidden])'));document.getElementById('c').textContent=k?n+'건':''}
 q.oninput=()=>run();function pick(v,mode=''){q.value=v;run(mode)}
}
</script></body></html>"""
    button_parts = []
    for label, value in [("전체", ""), ("채택", "채택"), ("불채택", "불채택"), ("후보", "후보"), ("폐기", "폐기"), ("v9", "v9")]:
        mode = ", 'accepted'" if label == "채택" else ""
        button_parts.append(f'<button onclick="pick(\'{value}\'{mode})">{label}</button>')
    buttons = "".join(button_parts)
    output = export_dir() / "전략기록_모아보기.html"
    output.parent.mkdir(parents=True, exist_ok=True)
    rendered = page.replace("__SUMMARY__", summary_markup).replace("__DETAILS__", details_markup)
    rendered = rendered.replace("__BUTTONS__", buttons).replace("__NAV__", "".join(nav)).replace("__BODY__", "\n".join(body))
    rendered = rendered.replace("__DATA__", summary_json)
    output.write_text(rendered, encoding="utf-8")
    return output
