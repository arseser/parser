import os
import threading
import uuid
import logging

from flask import Flask, render_template_string, request, send_file, jsonify

from parser import run_parser

app = Flask(__name__)
logger = logging.getLogger("app")

JOBS = {}  # job_id -> {"status": "running"|"done"|"error", "file": ..., "error": ...}

PAGE = """
<!doctype html>
<html lang="ru">
<head>
  <meta charset="utf-8">
  <title>Парсер Яндекс.Карт</title>
  <style>
    body { font-family: sans-serif; max-width: 640px; margin: 40px auto; padding: 0 16px; }
    input, button { padding: 8px; margin: 4px 0; width: 100%; box-sizing: border-box; font-size: 15px; }
    button { cursor: pointer; background: #ffcc00; border: none; font-weight: bold; }
    #status { margin-top: 16px; white-space: pre-wrap; }
    .note { color: #666; font-size: 13px; }
  </style>
</head>
<body>
  <h1>Парсер организаций с Яндекс.Карт</h1>
  <p class="note">Собирает организации без сайта, но с телефоном. Сбор может занять несколько минут.</p>
  <form id="form">
    <label>Поисковый запрос</label>
    <input name="query" placeholder="например: магазины Москва" required>
    <label>Сколько организаций собрать</label>
    <input name="count" type="number" value="20" min="1" max="200" required>
    <button type="submit">Запустить парсер</button>
  </form>
  <div id="status"></div>

<script>
const form = document.getElementById('form');
const statusDiv = document.getElementById('status');

form.addEventListener('submit', async (e) => {
  e.preventDefault();
  statusDiv.textContent = 'Запускаю парсер...';
  const data = new FormData(form);
  const res = await fetch('/run', { method: 'POST', body: new URLSearchParams(data) });
  const json = await res.json();
  if (json.error) {
    statusDiv.textContent = 'Ошибка: ' + json.error;
    return;
  }
  poll(json.job_id);
});

async function poll(jobId) {
  const res = await fetch('/status/' + jobId);
  const json = await res.json();
  if (json.status === 'running') {
    statusDiv.textContent = 'Идёт сбор данных, подожди...';
    setTimeout(() => poll(jobId), 3000);
  } else if (json.status === 'done') {
    statusDiv.innerHTML = 'Готово! <a href="/download/' + jobId + '">Скачать CSV</a>';
  } else if (json.status === 'error') {
    statusDiv.textContent = 'Ошибка: ' + json.error;
  }
}
</script>
</body>
</html>
"""


def _run_job(job_id: str, query: str, count: int):
    output_path = f"/tmp/{job_id}.csv"
    try:
        run_parser(query=query, count=count, headless=True, output_path=output_path)
        JOBS[job_id] = {"status": "done", "file": output_path}
    except Exception as e:
        logger.exception("Парсер упал с ошибкой")
        JOBS[job_id] = {"status": "error", "error": str(e)}


@app.route("/")
def index():
    return render_template_string(PAGE)


@app.route("/run", methods=["POST"])
def run():
    query = request.form.get("query", "").strip()
    try:
        count = int(request.form.get("count", 20))
    except ValueError:
        return jsonify({"error": "count должен быть числом"}), 400

    if not query:
        return jsonify({"error": "query обязателен"}), 400

    job_id = str(uuid.uuid4())
    JOBS[job_id] = {"status": "running"}
    thread = threading.Thread(target=_run_job, args=(job_id, query, count), daemon=True)
    thread.start()
    return jsonify({"job_id": job_id})


@app.route("/status/<job_id>")
def status(job_id):
    job = JOBS.get(job_id)
    if not job:
        return jsonify({"status": "error", "error": "unknown job"}), 404
    return jsonify(job)


@app.route("/download/<job_id>")
def download(job_id):
    job = JOBS.get(job_id)
    if not job or job.get("status") != "done":
        return "Файл ещё не готов", 404
    return send_file(job["file"], as_attachment=True, download_name="results.csv")


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port)
