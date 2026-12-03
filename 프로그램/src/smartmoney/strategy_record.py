"""Build a searchable HTML view of the strategy and validation records."""

from __future__ import annotations

import html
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
    sources = [root / "전략기록.md", root / "기록" / "검증기록" / "README.md"]
    sources = [source for source in sources if source.is_file()]
    if not sources:
        raise FileNotFoundError("전략 기록 원본 문서를 찾을 수 없습니다. '전략기록.md' 또는 '기록/검증기록/README.md'를 확인하세요.")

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

    page = """<!doctype html><html lang="ko"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>전략 기록 모아보기</title><style>
body{font:14px/1.55 'Malgun Gothic',sans-serif;margin:0;padding:0 16px 40px;background:#fff;color:#1c1c1c}
header{position:sticky;top:0;background:#fff;padding:10px 0;border-bottom:1px solid #ccc}
input{font-size:15px;padding:6px 10px;width:min(360px,100%);box-sizing:border-box}
button{font-size:13px;margin:4px 2px 0 0;padding:4px 10px;cursor:pointer}
nav a{display:inline-block;margin:6px 12px 0 0;font-size:12px;color:#0b57d0}
h1{font-size:15px;color:#666;margin-top:32px}h2{font-size:17px;scroll-margin-top:140px}
.w{overflow-x:auto}table{border-collapse:collapse;width:100%;min-width:640px}
th,td{border:1px solid #ddd;padding:6px 8px;text-align:left;vertical-align:top}th{background:#f1f3f4}
code{background:#f4f4f4;font-size:12px;word-break:break-all}
</style></head><body><header><input id="q" placeholder="검색: v9, 수급, 불채택, PBR …"> <span id="c"></span><br>
__BUTTONS__<br><nav>__NAV__</nav></header>
<p><b>주의:</b> 시험마다 기준선이 다릅니다. 다른 표·다른 날짜의 숫자는 바로 비교하지 마세요. [전략 기록] 버튼을 누를 때마다 원본 문서로 새로 만듭니다.</p>
__BODY__
<script>
const q=document.getElementById('q');
function run(mode=''){const k=q.value.trim().toLowerCase();let n=0;
document.querySelectorAll('.item').forEach(e=>{const text=e.textContent.toLowerCase();const accepted=mode!=='accepted'||(/채택/.test(text)&&!/(불채택|미채택)/.test(text));const ok=(!k||text.includes(k))&&accepted;e.hidden=!ok;if(ok)n++});
document.querySelectorAll('.w').forEach(w=>w.hidden=!w.querySelector('.item:not([hidden])'));
document.querySelectorAll('section').forEach(s=>s.hidden=!s.querySelector('.item:not([hidden])'));
document.getElementById('c').textContent=k?n+'건':''}
q.oninput=()=>run();
function pick(v,mode=''){q.value=v;run(mode)}
</script></body></html>"""
    buttons = "".join(
        f'<button onclick="pick(\'{value}\'{", \'accepted\'" if label == "채택" else ""})">{label}</button>'
        for label, value in [("전체", ""), ("채택", "채택"), ("불채택", "불채택"), ("후보", "후보"), ("폐기", "폐기"), ("v9", "v9")]
    )
    output = export_dir() / "전략기록_모아보기.html"
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(page.replace("__BUTTONS__", buttons).replace("__NAV__", "".join(nav)).replace("__BODY__", "\n".join(body)), encoding="utf-8")
    return output
