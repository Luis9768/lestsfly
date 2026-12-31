"""Fill application forms using only known facts: resume contact data and user-provided answers.

Nothing is guessed. A required question without a known answer is reported back so the
user can answer it (in the browser window, or permanently in data/application_answers.json).
"""

from __future__ import annotations

import json
import re
import unicodedata
from pathlib import Path
from typing import Any

# Tags each visible control with data-radar-id and describes it (radio groups become one entry).
_UPLOAD_MS = 2500
_OPTIONS_MS = 4000

_SCAN_JS = r"""
(root) => {
  const clean = s => (s || '').replace(/\s+/g, ' ').trim();
  const visible = e => !!(e.offsetWidth || e.offsetHeight || e.getClientRects().length)
    && getComputedStyle(e).visibility !== 'hidden';
  const byIds = ids => clean((ids || '').split(/\s+/).filter(Boolean)
    .map(i => (document.getElementById(i) || {}).innerText || '').join(' '));
  const ownLabel = e => {
    if (e.getAttribute('aria-labelledby')) {
      const t = byIds(e.getAttribute('aria-labelledby'));
      if (t) return t;
    }
    if (e.labels && e.labels.length) return clean(e.labels[0].innerText);
    return clean(e.getAttribute('aria-label') || e.placeholder || e.name || '');
  };
  const groupLabel = e => {
    const g = e.closest('fieldset,[role=radiogroup],[role=group]');
    if (!g) return clean(e.name);
    const l = g.querySelector('legend');
    return clean((l && l.innerText) || byIds(g.getAttribute('aria-labelledby'))
      || g.getAttribute('aria-label') || e.name);
  };
  const scope = root || document;
  const out = [], groups = {};
  window.__radarSeq = window.__radarSeq || 0;
  for (const e of scope.querySelectorAll('input,select,textarea')) {
    const type = (e.type || '').toLowerCase();
    if (['hidden', 'submit', 'button', 'reset', 'image', 'search', 'password'].includes(type)) continue;
    if (e.disabled || e.readOnly || e.getAttribute('aria-hidden') === 'true') continue;
    const label = ownLabel(e);
    const shown = visible(e) || (e.labels && [...e.labels].some(visible));
    if (type !== 'file' && !shown) continue;
    if (!e.dataset.radarId) e.dataset.radarId = String(++window.__radarSeq);
    const required = e.required || e.getAttribute('aria-required') === 'true';
    if (type === 'radio') {
      const key = e.name || groupLabel(e);
      if (!groups[key]) {
        const g = e.closest('fieldset,[role=radiogroup]');
        groups[key] = {kind: 'radio', label: groupLabel(e), required: false, filled: false, options: []};
        if (g && g.getAttribute('aria-required') === 'true') groups[key].required = true;
        out.push(groups[key]);
      }
      groups[key].required = groups[key].required || required || /\*\s*$/.test(groups[key].label);
      groups[key].filled = groups[key].filled || e.checked;
      groups[key].options.push({id: e.dataset.radarId, label});
      continue;
    }
    if (type === 'checkbox' && e.name && scope.querySelectorAll(`input[type=checkbox][name="${CSS.escape(e.name)}"]`).length > 1) {
      // "Select all that apply": answering any option satisfies the question.
      const key = 'check:' + e.name;
      if (!groups[key]) {
        const g = e.closest('fieldset,[role=group]');
        groups[key] = {kind: 'checkgroup', label: groupLabel(e), filled: false, options: []};
        groups[key].required = /\*\s*$/.test(groups[key].label) || !!(g && g.getAttribute('aria-required') === 'true');
        out.push(groups[key]);
      }
      groups[key].required = groups[key].required || required;
      groups[key].filled = groups[key].filled || e.checked;
      groups[key].options.push({id: e.dataset.radarId, label});
      continue;
    }
    const combo = e.getAttribute('role') === 'combobox';
    const kind = e.tagName === 'SELECT' ? 'select' : type === 'checkbox' ? 'checkbox'
      : type === 'file' ? 'file' : combo ? 'combobox' : 'text';
    let filled = !!clean(e.value);
    if (kind === 'checkbox') filled = e.checked;
    if (kind === 'file') filled = e.files.length > 0 || e.dataset.radarSent === '1';
    if (kind === 'select') {
      const o = e.selectedOptions[0];
      filled = !!(o && e.value && !/^(selec|escolh|choose|--)/i.test(clean(o.text)));
    }
    let needed = required || /(\*|\(obrigat[óo]ri[oa]\))\s*$/i.test(label);
    if (kind === 'combobox') {
      // react-select: typed text is not an answer, only the chosen value is.
      const c = e.closest('[class*=control]');
      if (c && c.querySelector('[class*=value-container],[class*=ValueContainer]')) {
        filled = !!c.querySelector('[class*=single-value],[class*=singleValue],[class*=multi-value],[class*=multiValue]');
      }
      for (let n = e.parentElement, i = 0; n && i < 6 && !needed; n = n.parentElement, i++) {
        if (n.querySelectorAll('[role=combobox]').length > 1) break;
        needed = !!n.querySelector('input[aria-hidden=true][required]');
      }
    }
    out.push({
      kind, id: e.dataset.radarId, label, inputType: type, name: clean(e.name + ' ' + e.id),
      required: needed, filled, hints: clean((e.getAttribute('autocomplete') || '') + ' ' + (e.accept || '')),
      options: kind === 'select' ? [...e.options].map(o => ({id: o.value, label: clean(o.text)})) : [],
    });
  }
  return out;
}
"""


# Never filled automatically, not even from the user's answers file.
_SENSITIVE = re.compile(
    r"\b(cpf|rg|cnh|passaporte|passport|identidade(?! (de genero|racial))|(numero|n) do documento|pis|ctps|titulo de eleitor|ssn|senha|password)\b"
)
# No honest application form asks for these: a sign of data theft.
_FRAUD_FIELDS = re.compile(
    r"\b(cartao de credito|(numero|validade|dados|nome) (do|no|impresso no) cartao|card ?number|credit card|cvv|cvc|"
    r"cc (number|csc|exp)|dados bancarios|conta (bancaria|corrente)|agencia bancaria|chave pix|"
    r"senha do (banco|cartao|e ?mail)|codigo sms)\b|^((numero da )?(agencia|conta)( com digito| e conta)?|pix)$"
)
# "Tem experiência com conta corrente?" is a question about the work.
_ABOUT_WORK = re.compile(r"\b(experiencia|trabalhou|atuou|conhecimentos?|projetos?|experience)\b")
_GENERIC_UPLOAD = re.compile(r"(anexar|anexo|attach|upload|file|files|arquivo|escolher|selecionar|enviar|choose| )+")


def normalize(text: str) -> str:
    """Lowercase, strip accents, punctuation and repeated spaces."""
    plain = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", " ", plain).strip()


class AnswerBook:
    """Resolves a form question to a known answer, or None when nothing is known."""

    def __init__(self, personal: dict[str, str], answers_path: Path | None = None) -> None:
        full_name = " ".join(
            w.lower() if w.lower() in ("de", "da", "do", "das", "dos", "e") else w.capitalize()
            for w in personal.get("full_name", "").split()
        )
        first, _, last = full_name.partition(" ")
        linkedin = personal.get("linkedin", "")
        github = personal.get("github", "")
        # Whole-label patterns: "Nome da empresa atual" must never receive the candidate's name.
        self._personal: list[tuple[str, str]] = [
            (r"(first name|primeiro nome|preferred (first )?name|nome)", first),
            (r"(last name|surname|family name|sobrenome|ultimo nome)", last),
            (r"((seu )?nome completo|full name|name|your name)", full_name),
            (r"((seu |your )?e ?mail( address)?|endereco de e ?mail)", personal.get("email", "")),
            (
                r"((numero de |mobile )?(telefone|celular|phone|whatsapp)( number| celular| com ddd)?)",
                personal.get("phone", ""),
            ),
            (r"((url do |perfil (do |no )?|your )?linkedin( profile| url| perfil)*)", self._url(linkedin)),
            (r"((url do |perfil (do |no )?|your )?github( profile| url| perfil)*)", self._url(github)),
        ]
        self._full_name = full_name
        self._custom: list[tuple[re.Pattern[str], str]] = []
        if answers_path and answers_path.exists():
            for row in json.loads(answers_path.read_text(encoding="utf-8")).get("answers", []):
                answer = str(row.get("answer", "")).strip()
                if row.get("match") and answer:
                    self._custom.append((re.compile(row["match"]), answer))

    @staticmethod
    def _url(value: str) -> str:
        return value if not value or value.startswith("http") else f"https://{value}"

    def resolve(self, label: str, has_last_name_field: bool = True) -> str | None:
        key = re.sub(r" (obrigatorio|required|opcional|optional)$", "", normalize(label))
        if _SENSITIVE.search(key) or _FRAUD_FIELDS.search(key):
            return None
        for pattern, answer in self._custom:
            if pattern.search(key):
                return answer
        if key == "nome" and not has_last_name_field:
            return self._full_name or None
        for pattern_text, answer in self._personal:
            if answer and re.fullmatch(pattern_text, key):
                return answer
        return None


def match_option(options: list[dict[str, str]], answer: str) -> dict[str, str] | None:
    """Pick the option equal to the answer, or the single one starting with it."""
    wanted = normalize(answer)
    exact = [o for o in options if normalize(o["label"]) == wanted]
    if exact:
        return exact[0]
    partial = [o for o in options if normalize(o["label"]).startswith(wanted + " ")]
    return partial[0] if len(partial) == 1 else None


def _is_resume_field(field: dict[str, Any]) -> bool:
    text = normalize(f"{field['label']} {field.get('name', '')}")
    if re.search(r"cover|carta|photo|foto|portfolio", text):
        return False
    return bool(re.search(r"resume|curriculo|curriculum|\bcv\b", text))


def _is_generic_upload(field: dict[str, Any]) -> bool:
    text = normalize(f"{field['label']} {field.get('name', '')}")
    return "image" not in field.get("hints", "") and (not text or bool(_GENERIC_UPLOAD.fullmatch(text)))


def fill_form(
    frame: Any, book: AnswerBook, resume_pdf: Path, root_selector: str | None = None
) -> list[str]:
    """Fill empty known fields and return the labels of required questions still unanswered."""

    def scan() -> list[dict[str, Any]]:
        roots = frame.query_selector_all(root_selector) if root_selector else []
        return frame.evaluate(_SCAN_JS, roots[-1] if roots else None)

    def control(radar_id: str) -> Any:
        return frame.locator(f'[data-radar-id="{radar_id}"]').first

    fields = scan()
    has_last_name = any(
        re.search(r"sobrenome|last name|surname|ultimo nome", normalize(f["label"])) for f in fields
    )
    files = [f for f in fields if f["kind"] == "file" and not f["filled"]]
    for field in files:
        if _is_resume_field(field) or (len(files) == 1 and _is_generic_upload(field)):
            upload = control(field["id"])
            try:
                # Some sites clear the input after reading the file: the mark avoids sending it again.
                upload.evaluate("e => { e.dataset.radarSent = '1'; }")
                upload.set_input_files(str(resume_pdf), timeout=10000)
                frame.wait_for_timeout(_UPLOAD_MS)
            except Exception:
                if upload.count():
                    upload.evaluate("e => { delete e.dataset.radarSent; }")

    for field in fields:
        if field["filled"] or field["kind"] == "file":
            continue
        if _SENSITIVE.search(normalize(field.get("name", ""))):
            continue
        answer = book.resolve(field["label"], has_last_name)
        if answer is None:
            continue
        try:
            _fill_one(frame, control, field, answer)
        except Exception:
            # The rescan below reports the field as unanswered instead of aborting the form.
            continue

    frame.wait_for_timeout(300)
    return [
        (f["label"] or f.get("name") or "campo sem rótulo")[:140]
        for f in scan()
        if f["required"] and not f["filled"]
    ]


def fraud_fields(frame: Any) -> list[str]:
    """Labels on screen that ask for card or bank data."""
    found = []
    for field in frame.evaluate(_SCAN_JS, None):
        if field["kind"] not in ("text", "select") or _ABOUT_WORK.search(normalize(field["label"])):
            continue
        texts = (field["label"], field.get("name", ""), field.get("hints", ""))
        if any(_FRAUD_FIELDS.search(normalize(text)) for text in texts):
            found.append((field["label"] or field["name"])[:80])
    return found


def _fill_one(frame: Any, control: Any, field: dict[str, Any], answer: str) -> None:
    kind = field["kind"]
    if kind == "text":
        control(field["id"]).fill(answer, timeout=5000)
    elif kind == "select":
        option = match_option(field["options"], answer)
        if option:
            control(field["id"]).select_option(value=option["id"], timeout=5000)
    elif kind in ("radio", "checkgroup"):
        option = match_option(field["options"], answer)
        if option:
            control(option["id"]).check(force=True, timeout=5000)
    elif kind == "checkbox":
        if normalize(answer) in ("sim", "yes", "true"):
            control(field["id"]).check(force=True, timeout=5000)
    elif kind == "combobox":
        box = control(field["id"])
        box.click(timeout=5000)
        box.fill(answer, timeout=5000)
        choices = frame.locator('[role="option"]:visible')
        option = None
        for _ in range(_OPTIONS_MS // 400):  # Places are searched on the server while typing.
            frame.wait_for_timeout(400)
            labels = [{"id": str(i), "label": t} for i, t in enumerate(choices.all_inner_texts())]
            option = match_option(labels, answer)
            if option:
                break
        if option:
            choices.nth(int(option["id"])).click(timeout=5000)
        else:
            # Tab would pick the highlighted option and Escape could close the whole form.
            box.fill("")
            box.blur()
