# -*- coding: utf-8 -*-
"""小八助手 · 云端独立部署版
无需 PySide6/GUI，可在任何云平台（Render/Railway/VPS）独立运行。
"""
import json, socket, queue, base64, io, re, threading, time, os
from pathlib import Path
from flask import Flask, request, Response, jsonify, send_from_directory, send_file

# ===== 配置 =====
BASE_DIR = Path(__file__).resolve().parent
DEEPSEEK_API_KEY = os.environ.get("DEEPSEEK_API_KEY", "")
DEEPSEEK_BASE_URL = "https://api.deepseek.com"
DEEPSEEK_MODEL = "deepseek-chat"
MAX_ROUNDS = 8
MAX_TOKENS = 6000
DATA_DIR = BASE_DIR / "MES_data"
if not DATA_DIR.exists():
    # 云端不设 MES 数据，走 pure chat
    DATA_DIR = None

# ===== Flask =====
template_dir = BASE_DIR / "templates"
if not template_dir.exists():
    template_dir = BASE_DIR / "web"
app = Flask(__name__, template_folder=str(template_dir))

# ===== 简易缓存 =====
CACHE = {}

def cache_get(q):
    return CACHE.get(q.strip())

def cache_set(q, a):
    CACHE[q.strip()] = a
    while len(CACHE) > 200:
        CACHE.pop(next(iter(CACHE)))

# ===== 图表生成 =====
def make_charts(answer):
    charts = []
    tables = re.findall(r'\|[^\n]+\|\n\|[-:\s|]+\|\n(?:\|[^\n]+\|\n?)*', answer)
    for tbl in tables[:2]:
        rows = [r.strip() for r in tbl.strip().split('\n') if r.strip().startswith('|') and '---' not in r]
        if len(rows) < 2: continue
        try:
            import matplotlib; matplotlib.use('Agg')
            import matplotlib.pyplot as plt
            plt.rcParams['font.sans-serif'] = ['Microsoft YaHei', 'SimHei', 'DejaVu Sans']
            plt.rcParams['axes.unicode_minus'] = False
            headers = [c.strip() for c in rows[0].split('|')[1:-1]]
            all_cols = []
            for r in rows[1:]:
                cells = [re.sub(r'\*\*|`', '', c.strip()) for c in r.split('|')[1:-1]]
                cleaned = []
                for cell in cells:
                    c2 = re.sub(r'[笔个件万元位次名号条批次]+\s*$', '', cell)
                    c2 = c2.replace(',', '').replace('%', '').replace(' ', '')
                    cleaned.append(c2)
                all_cols.append(cleaned)
            num_cols = []
            for ci in range(min(len(headers), len(all_cols[0]))):
                nums = sum(1 for cells in all_cols if cells[ci] and cells[ci].replace('.','').replace('-','').isdigit())
                if nums >= max(1, len(all_cols) * 0.3):
                    num_cols.append(ci)
            if not num_cols: continue
            labels = [cells[0][:18] for cells in all_cols]
            colors = ['#2563eb', '#3b82f6', '#60a5fa', '#8b5cf6', '#f59e0b', '#34d399']
            fig = plt.figure(figsize=(7.5, max(3, 0.5*len(labels)+2)), dpi=150, facecolor='white')
            ax = fig.add_subplot(111); ax.set_facecolor('white')
            bar_h = 0.6 / max(1, len(num_cols))
            for nci, ci in enumerate(num_cols):
                vals = [float(cells[ci].replace('%','')) if cells[ci] and cells[ci].replace('.','').replace('-','').isdigit() else 0 for cells in all_cols]
                y_pos = [y + nci*bar_h for y in range(len(labels))]
                ax.barh(y_pos, vals, bar_h*0.9, label=headers[ci] if ci<len(headers) else '', color=colors[nci%len(colors)], zorder=3)
            ax.set_yticks([y+(len(num_cols)-1)*bar_h/2 for y in range(len(labels))])
            ax.set_yticklabels(labels, fontsize=9)
            ax.legend(fontsize=8); ax.spines['top'].set_visible(False)
            ax.spines['right'].set_visible(False); ax.spines['left'].set_visible(False)
            ax.tick_params(left=False); ax.xaxis.grid(True, alpha=0.3, linestyle='--', linewidth=0.5, color='#cbd5e1')
            ax.set_axisbelow(True); fig.tight_layout(pad=2.5)
            buf = io.BytesIO(); fig.savefig(buf, format='png', dpi=150, bbox_inches='tight', facecolor='white')
            plt.close(fig); buf.seek(0)
            charts.append({'title': '📊 数据图', 'b64': base64.b64encode(buf.read()).decode()})
        except Exception: pass
    return charts

# ===== DeepSeek Agent =====
SYSTEM_PROMPT = """你是工厂老板的 AI 管理助手「小八」，基于 MES 数据分析公司运营。
【回答纪律】禁止描述思考过程。用数字说话，开门见山，简洁易懂。公司问题常是几个模块相互导致。
【输出格式】1.数据表格(markdown,≤5列) 2.--- 3.跨模块分析(- 格式) 4.--- 5.解决建议(- 格式,2-3条,可执行)
只输出最终结论。"""

def run_agent(question, q_in):
    if not DEEPSEEK_API_KEY:
        q_in.put("老板您好！我是小八 👋\n\n云端版本暂未配置 DeepSeek API key。\n请设置环境变量 DEEPSEEK_API_KEY 后重启服务。")
        q_in.put("__DONE__")
        return
    import openai
    client = openai.OpenAI(api_key=DEEPSEEK_API_KEY, base_url=DEEPSEEK_BASE_URL)
    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": f"老板问题：{question}\n请分析并输出结论。"},
    ]
    # 检测 RETRY 前缀
    is_retry = question.startswith("RETRY:")
    if is_retry:
        orig = question[6:]
        messages[1]["content"] = f"老板对关于「{orig}」的建议不满意，请换不同角度，只给出全新的解决建议（2-4条，可执行）。"
    final = ""
    for rnd in range(MAX_ROUNDS):
        q_in.put(f"── Loop {rnd+1} ──\n")
        try:
            resp = client.chat.completions.create(model=DEEPSEEK_MODEL, messages=messages, max_tokens=MAX_TOKENS, stream=True)
        except Exception as e:
            q_in.put(f"\n❌ {e}\n"); q_in.put("__DONE__"); return
        content_parts = []
        for chunk in resp:
            d = chunk.choices[0].delta if chunk.choices else None
            if d and d.content:
                content_parts.append(d.content)
                q_in.put(d.content)
        content = "".join(content_parts)
        if content.strip(): final = content
        messages.append({"role": "assistant", "content": content})
        # 无工具调用时直接收敛
        q_in.put("__DONE__")
        return
    q_in.put("__DONE__")

# ===== 路由 =====
@app.route("/")
def index():
    html_path = BASE_DIR / "web" / "index.html"
    if html_path.exists():
        return send_file(str(html_path))
    return "小八助手云服务运行中", 200

@app.route("/chat", methods=["POST"])
def chat():
    data = request.get_json(silent=True) or {}
    q = (data.get("question") or "").strip()
    if not q: return jsonify({"error": "问题不能为空"}), 400
    cached = cache_get(q)
    if cached:
        charts = make_charts(cached)
        return jsonify({"cached": True, "answer": cached, "charts": charts})
    def gen():
        q_in = queue.Queue()
        t = threading.Thread(target=run_agent, args=(q, q_in), daemon=True)
        t.start()
        buf = []
        while True:
            try:
                item = q_in.get(timeout=120)
                if item == "__DONE__":
                    final = "".join(buf)
                    cache_set(q, final)
                    for c in make_charts(final):
                        yield f"data: {json.dumps({'chart': c})}\n\n"
                    break
                try:
                    d = json.loads(item)
                    if "__chart" in d:
                        yield f"data: {json.dumps({'chart': d['__chart']})}\n\n"
                        continue
                except: pass
                buf.append(item)
                yield f"data: {json.dumps({'text': item})}\n\n"
            except queue.Empty:
                break
    return Response(gen(), content_type="text/event-stream")

@app.route("/api/questions")
def api_questions():
    return jsonify({"生产": [], "仓库": [], "质量": [], "追溯": []})

@app.route("/health")
def health():
    return jsonify({"status": "ok", "model": DEEPSEEK_MODEL})

if __name__ == "__main__":
    port = int(os.environ.get("PORT", 8080))
    print(f"小八云端启动 http://0.0.0.0:{port}")
    app.run(host="0.0.0.0", port=port)
