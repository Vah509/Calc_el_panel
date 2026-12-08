# app/backup/page.py
# ============================================================
# Рендер HTML-страницы /backup. Тот же паттерн, что
# app/processors/page.py: jinja_env.from_string(...).render(...).
# Alpine.js, никакой сборки. Скачивание — через fetch POST + Blob,
# потому что нужен заголовок с ключом, а простая ссылка (GET) не
# подходит: экспорт сознательно не доступен по GET.
# ============================================================

_PAGE_TEMPLATE_SOURCE = """
{% extends "base.html" %}
{% block content %}
<div x-data="backupPage()">

  <div class="topbar">
    <div class="topbar-title">
      <h1>Экспорт / импорт данных</h1>
    </div>
  </div>

  <div style="padding: 20px; max-width: 640px;">
    <div id="js-error-banner" style="display:none; background:#f3e6e3; border:1px solid #9c3b2e; color:#9c3b2e; padding:10px 16px; margin-bottom:14px; border-radius:6px; font-size:13px; white-space:pre-wrap;"></div>
    <div id="js-result-banner" style="display:none; background:#e6f0e6; border:1px solid #2e6b3b; color:#2e6b3b; padding:10px 16px; margin-bottom:14px; border-radius:6px; font-size:13px; white-space:pre-wrap;"></div>

    {% if token_required %}
    <div class="field" style="margin-bottom:16px;">
      <label>Ключ (BACKUP_TOKEN)</label>
      <input type="password" x-model="token" autocomplete="off">
    </div>
    {% endif %}

    <h2 style="font-size:16px; margin:0 0 8px;">Экспорт</h2>
    <p style="font-size:13px; color:var(--ink-soft); margin:0 0 12px;">
      Скачивает ВСЕ данные (справочники, документы, константы, счётчики номеров) одним файлом JSON.
      Подходит и для Railway (Postgres), и для локального запуска (SQLite).
    </p>
    <button type="button" class="btn btn-primary" :disabled="busy" @click="doExport()">
      <span x-show="!busy">Скачать файл данных</span>
      <span x-show="busy">Подождите…</span>
    </button>

    <hr style="margin:28px 0; border:none; border-top:1px solid var(--line, #ddd);">

    <h2 style="font-size:16px; margin:0 0 8px;">Импорт</h2>
    <p style="font-size:13px; color:var(--ink-soft); margin:0 0 12px;">
      По умолчанию загружает данные только в ПУСТУЮ базу. Чтобы заменить уже существующие данные,
      отметьте «Заменить все данные» и впишите слово {{ confirm_word }} — текущие данные будут стёрты.
      Импорт выполняется целиком: при любой ошибке база остаётся как была.
    </p>

    <div class="field" style="margin-bottom:12px;">
      <label>Файл данных (.json)</label>
      <input type="file" accept=".json,application/json" @change="file = $event.target.files[0]">
    </div>

    <label style="display:flex; align-items:center; gap:8px; font-size:13.5px; font-weight:400; margin-bottom:12px; cursor:pointer;">
      <input type="checkbox" x-model="replace">
      <span>Заменить все данные в базе</span>
    </label>

    <div class="field" style="margin-bottom:16px;" x-show="replace">
      <label>Для подтверждения впишите: {{ confirm_word }}</label>
      <input type="text" x-model="confirmText" autocomplete="off">
    </div>

    <button type="button" class="btn btn-primary" :disabled="busy || !file" @click="doImport()">
      <span x-show="!busy">Загрузить данные</span>
      <span x-show="busy">Подождите…</span>
    </button>
  </div>

</div>
<script>
function backupPage() {
  function showError(text) {
    const b = document.getElementById('js-error-banner');
    b.textContent = text; b.style.display = 'block';
  }
  function showResult(text) {
    const b = document.getElementById('js-result-banner');
    b.textContent = text; b.style.display = 'block';
  }
  function clearBanners() {
    document.getElementById('js-error-banner').style.display = 'none';
    document.getElementById('js-result-banner').style.display = 'none';
  }

  return {
    token: '',
    file: null,
    replace: false,
    confirmText: '',
    busy: false,

    headers() {
      return this.token ? { 'X-Backup-Token': this.token } : {};
    },

    async doExport() {
      clearBanners();
      this.busy = true;
      try {
        const res = await fetch('/api/backup/export', { method: 'POST', headers: this.headers() });
        if (!res.ok) {
          const data = await res.json().catch(() => ({}));
          showError(data.detail || 'Ошибка экспорта');
          return;
        }
        const blob = await res.blob();
        const cd = res.headers.get('Content-Disposition') || '';
        const m = cd.match(/filename="([^"]+)"/);
        const a = document.createElement('a');
        a.href = URL.createObjectURL(blob);
        a.download = m ? m[1] : 'elektroshchit_backup.json';
        document.body.appendChild(a);
        a.click();
        a.remove();
        setTimeout(() => URL.revokeObjectURL(a.href), 10000);
        showResult('Файл сформирован. Строк в файле: ' + (res.headers.get('X-Backup-Rows') || '?') + '.');
      } catch (err) {
        showError(String(err));
      } finally {
        this.busy = false;
      }
    },

    async doImport() {
      clearBanners();
      if (this.replace && !confirm('Все текущие данные в базе будут стёрты и заменены данными из файла. Продолжить?')) {
        return;
      }
      this.busy = true;
      try {
        const form = new FormData();
        form.append('file', this.file);
        form.append('replace', this.replace ? 'true' : 'false');
        form.append('confirm', this.confirmText);
        const res = await fetch('/api/backup/import', { method: 'POST', headers: this.headers(), body: form });
        const data = await res.json().catch(() => ({}));
        if (!res.ok) {
          showError(typeof data.detail === 'string' ? data.detail : JSON.stringify(data.detail || data));
          return;
        }
        let text = data.message;
        const skipped = Object.keys(data.skipped_columns || {});
        if (skipped.length) text += '\\nПропущены колонки, которых нет в этой версии: ' + JSON.stringify(data.skipped_columns);
        if ((data.unknown_tables || []).length) text += '\\nПропущены таблицы, которых нет в этой версии: ' + data.unknown_tables.join(', ');
        showResult(text);
      } catch (err) {
        showError(String(err));
      } finally {
        this.busy = false;
      }
    },
  };
}
</script>
{% endblock %}
"""


def render_backup_page(jinja_env, token_required: bool, confirm_word: str) -> str:
    template = jinja_env.from_string(_PAGE_TEMPLATE_SOURCE)
    return template.render(token_required=token_required, confirm_word=confirm_word)
