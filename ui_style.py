"""Screen look only: fixed CSS, the top banner and card helpers.

Nothing here reads user input or decides what a button may do. All text is fixed in this file.
"""

CSS = """
<style>
/* Page background and width */
.stApp { background: #F3F6FB; }
[data-testid="stMainBlockContainer"] { max-width: 1280px; padding-top: 2.2rem; }
[data-testid="stHeader"] { background: transparent; }

/* Top banner */
.aib-hero { background: linear-gradient(120deg, #1E3A8A 0%, #2563EB 60%, #3B82F6 100%);
  color: #FFFFFF; border-radius: 18px; padding: 26px 32px; box-shadow: 0 8px 24px rgba(30, 58, 138, .25); }
.aib-hero h1 { color: #FFFFFF; font-size: 2.1rem; font-weight: 800; margin: 0 0 6px 0; padding: 0; }
.aib-hero p { margin: 0; font-size: 1.02rem; opacity: .92; }

/* Step bar */
.aib-steps { display: flex; align-items: center; gap: 0; margin: 18px 0 6px 0; background: #FFFFFF;
  border-radius: 16px; padding: 18px 24px; box-shadow: 0 2px 10px rgba(15, 23, 42, .06); }
.aib-step { display: flex; align-items: center; gap: 10px; white-space: nowrap; }
.aib-dot { width: 38px; height: 38px; border-radius: 50%; display: flex; align-items: center; justify-content: center;
  font-weight: 800; font-size: 1.05rem; border: 2px solid #CBD5E1; color: #64748B; background: #FFFFFF; }
.aib-name { font-weight: 600; color: #64748B; font-size: 1.02rem; }
.aib-step.done .aib-dot { background: #16A34A; border-color: #16A34A; color: #FFFFFF; }
.aib-step.done .aib-name { color: #166534; }
.aib-step.current .aib-dot { background: #2563EB; border-color: #2563EB; color: #FFFFFF;
  box-shadow: 0 0 0 5px rgba(37, 99, 235, .18); }
.aib-step.current .aib-name { color: #1E3A8A; font-weight: 800; }
.aib-now { font-size: .78rem; background: #DBEAFE; color: #1E40AF; border-radius: 999px; padding: 2px 8px; margin-left: 2px; }
.aib-line { flex: 1; height: 3px; background: #E2E8F0; margin: 0 14px; border-radius: 2px; min-width: 24px; }
.aib-line.done { background: #16A34A; }
/* Narrow windows: wrap the steps instead of running past the card */
.aib-steps { flex-wrap: wrap; row-gap: 12px; }
@media (max-width: 1250px) {
  .aib-line { flex: 0 0 24px; margin: 0 8px; }
  .aib-now { display: none; }
}

/* Cards: containers created with a key starting with "card_" */
[class*="st-key-card_"] { background: #FFFFFF; border-radius: 16px; padding: 22px 26px;
  box-shadow: 0 2px 12px rgba(15, 23, 42, .07); border: 1px solid #E5EAF2; }

/* Step 4 sentence cards: the two folded boxes sit side by side, and stack when each would be under 260px. */
[class*="st-key-simple_fold_"] > [data-testid="stLayoutWrapper"] { flex-basis: 260px; }

/* Headings */
[data-testid="stMain"] h2 { border-left: 6px solid #2563EB; padding-left: 12px; color: #0F172A; }
[data-testid="stMain"] h3 { color: #1E3A8A; }

/* Buttons */
[data-testid="stBaseButton-secondary"], [data-testid="stBaseButton-primary"] {
  border-radius: 10px; padding: 0.5rem 1.1rem; font-weight: 600; }
[data-testid="stBaseButton-primary"] { box-shadow: 0 4px 12px rgba(37, 99, 235, .30); }
[data-testid="stBaseButton-secondary"] { border-color: #BFCDE3; background: #FFFFFF; }
[data-testid="stBaseButton-secondary"]:hover { border-color: #2563EB; color: #1D4ED8; }

/* Folded boxes and notices */
[data-testid="stExpander"] details { background: #FFFFFF; border-radius: 12px; }
[data-testid="stAlert"] > div { border-radius: 12px; }

/* Sidebar: dark navy menu */
[data-testid="stSidebar"] { background: #0F1E3A; }
[data-testid="stSidebar"] * { color: #E2E8F0; }
[data-testid="stSidebar"] [data-testid="stCaptionContainer"] * { color: #CBD5E1; }
[data-testid="stSidebar"] [data-testid="stRadioOption"] { padding: 6px 8px; border-radius: 8px; margin-bottom: 2px; }
[data-testid="stSidebar"] [data-testid="stRadioOption"]:hover { background: rgba(255, 255, 255, .08); }
[data-testid="stSidebar"] [data-testid="stRadioOption"]:has(input:checked) { background: #2563EB; }
[data-testid="stSidebar"] [data-testid="stRadioOption"]:has(input:checked) * { color: #FFFFFF; font-weight: 700; }
[data-testid="stSidebar"] [data-testid="stCheckbox"] label:has(input:not(:checked)) > div:first-of-type {
  background-color: #475569 !important; }
.aib-brand { font-size: 1.15rem; font-weight: 800; color: #FFFFFF; margin: 0 0 2px 0; }
.aib-brand-sub { font-size: .85rem; color: #CBD5E1; margin: 0 0 6px 0; }
</style>
"""

BANNER = ('<div class="aib-hero"><h1>AI 블로그 자동화</h1>'
          '<p>주제 → 자료 → 원고 → 검수 순서로 진행합니다. 마지막 게시는 사람이 직접 합니다.</p></div>')

SIDEBAR_BRAND = ('<p class="aib-brand">📝 AI 블로그 자동화</p>'
                 '<p class="aib-brand-sub">왼쪽 번호 순서대로 진행하세요</p>')


# Browser auto-translation rewrote screen words (e.g. "일치" shown as "요소") because Streamlit's
# page says lang="en". This fixed script marks the page as Korean and asks browsers not to translate.
# It only sets page attributes; it reads no input and sends nothing.
NO_TRANSLATE = (
    '<script>(function () {'
    'var root = document.documentElement;'
    'root.setAttribute("lang", "ko");'
    'root.setAttribute("translate", "no");'
    'root.classList.add("notranslate");'
    'if (document.body) { document.body.setAttribute("translate", "no"); document.body.classList.add("notranslate"); }'
    'if (!document.querySelector(\'meta[name="google"][content="notranslate"]\')) {'
    'var meta = document.createElement("meta"); meta.name = "google"; meta.content = "notranslate";'
    'document.head.appendChild(meta); }'
    '})();</script>'
)


def block_translation(st):
    """Call right after set_page_config so every screen, including recovery, is covered."""
    st.html(NO_TRANSLATE, unsafe_allow_javascript=True)


def apply(st):
    st.html(CSS)
    st.sidebar.html(SIDEBAR_BRAND)


def banner(st):
    st.html(BANNER)


def card(st, name):
    """A white card around one screen part. The key only names the box; widget keys are unchanged."""
    return st.container(key='card_' + name)
