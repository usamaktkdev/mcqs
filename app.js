/* ============================================================
   ETEA Maths MCQ Practice App — Core Vanilla JS Engine
   Static GitHub Pages ready · Zero dependencies
   ============================================================ */

(() => {
  'use strict';

  const MANIFEST_URL = 'data/manifest.json';
  const MISTAKES_STORAGE_KEY = 'etea_maths_mistakes_v1';
  const LETTERS = ['A', 'B', 'C', 'D'];

  // Safeguard patterns: keep options in their original fixed order when matched
  const FIXED_OPTION_PATTERNS = [
    /\ball\s+of\s+(?:the\s+)?(?:above|these)\b/i,
    /\bnone\s+of\s+(?:the\s+)?(?:above|these)\b/i,
    /\bboth\s+\(?[a-d]\)?\s*(?:and|&)\s*\(?[a-d]\)?(?:\b|(?=\s|$|[.,;)]))/i,
    /\bonly\s+\(?[a-d]\)?\s*(?:and|&)\s*\(?[a-d]\)?(?:\b|(?=\s|$|[.,;)]))/i,
    /\([a-d]\)\s*(?:and|&)\s*\([a-d]\)/i,
    /\boptions?\s+[a-d]\s*(?:and|&)\s*[a-d]\b/i
  ];

  // -------------------- Application State --------------------
  const state = {
    manifest: null,
    chapterCache: new Map(), // file -> Array<EnrichedQuestion>
    mistakes: loadMistakes(), // { [id]: { id, classId, className, chapterId, chapterTitle, chapterFile, wrongCount, lastMissedAt } }

    currentView: 'home',
    selectedClassId: null,

    // Picker context
    picker: {
      title: '',
      subtitle: '',
      pool: [],
      returnView: 'home',
      isRedoMode: false
    },

    // Active quiz session
    quiz: {
      title: '',
      subtitle: '',
      pool: [],        // Full pool used to spawn this session (for "Practice Again")
      sessionSize: 0,
      questions: [],   // Prepared shuffled questions for this run
      index: 0,
      score: 0,
      answered: false,
      isRedoMode: false,
      missedThisSession: [],  // Original enriched question objects missed in this session
      clearedThisSession: 0,
      returnView: 'home'
    },

    // Mistakes review context
    mistakesContext: {
      scope: 'all', // 'all' | 'class' | 'session'
      classId: null,
      sessionQuestions: [],
      title: 'Mistakes Bank',
      returnView: 'home',
      resolvedQuestions: []
    },

    modalConfirmFn: null
  };

  // -------------------- DOM References --------------------
  const $ = (id) => document.getElementById(id);

  const views = {
    home: $('view-home'),
    class: $('view-class'),
    picker: $('view-picker'),
    quiz: $('view-quiz'),
    results: $('view-results'),
    mistakes: $('view-mistakes')
  };

  // -------------------- Utility Functions --------------------
  function fisherYatesShuffle(arr) {
    const copy = arr.slice();
    for (let i = copy.length - 1; i > 0; i--) {
      const j = Math.floor(Math.random() * (i + 1));
      [copy[i], copy[j]] = [copy[j], copy[i]];
    }
    return copy;
  }

  function hasFixedOptionOrder(options) {
    return options.some((opt) =>
      FIXED_OPTION_PATTERNS.some((pattern) => pattern.test(String(opt || '')))
    );
  }

  /**
   * Prepares a question for display:
   * Shuffles options A/B/C/D and updates answerIndex unless safeguard triggers.
   */
  function prepareQuestion(q) {
    const originalOptions = Array.isArray(q.options) ? q.options.slice() : [];
    const originalAnswerIndex = Number(q.answerIndex);

    if (originalOptions.length < 2 || hasFixedOptionOrder(originalOptions)) {
      return {
        ...q,
        displayOptions: originalOptions,
        displayAnswerIndex: originalAnswerIndex,
        optionsShuffled: false
      };
    }

    const indexed = originalOptions.map((text, idx) => ({
      text,
      isCorrect: idx === originalAnswerIndex
    }));

    const shuffled = fisherYatesShuffle(indexed);
    const newAnswerIndex = shuffled.findIndex((item) => item.isCorrect);

    return {
      ...q,
      displayOptions: shuffled.map((item) => item.text),
      displayAnswerIndex: newAnswerIndex,
      optionsShuffled: true
    };
  }

  /**
   * Dynamically builds session size presets strictly less than total:
   * [10, 20, 50, 100, 150, 200, 300, 400, 500, 600, 700, 800, ...]
   */
  function getSessionSizePresets(total) {
    const presets = [];
    const base = [10, 20, 50, 100, 150, 200];
    for (const n of base) {
      if (n < total) presets.push(n);
    }
    let next = 300;
    while (next < total) {
      presets.push(next);
      next += next < 2000 ? 100 : 500;
    }
    return presets;
  }

  function renderMath(element) {
    if (!element || typeof window.renderMathInElement !== 'function') return;
    try {
      window.renderMathInElement(element, {
        delimiters: [
          { left: '$$', right: '$$', display: true },
          { left: '$', right: '$', display: false },
          { left: '\\[', right: '\\]', display: true },
          { left: '\\(', right: '\\)', display: false }
        ],
        throwOnError: false,
        strict: false
      });
    } catch (_) {
      // Fallback gracefully to plain Unicode text
    }
  }

  function showStatus(message, type = 'info') {
    const el = $('global-status');
    el.textContent = message;
    el.className = `status-banner ${type}`;
  }

  function hideStatus() {
    $('global-status').classList.add('hidden');
  }

  function pluralize(count, singular, plural = `${singular}s`) {
    return `${count} ${count === 1 ? singular : plural}`;
  }

  // -------------------- Mistakes Persistence (localStorage) --------------------
  function loadMistakes() {
    try {
      const raw = localStorage.getItem(MISTAKES_STORAGE_KEY);
      if (!raw) return {};
      const parsed = JSON.parse(raw);
      return parsed && typeof parsed === 'object' ? parsed : {};
    } catch (_) {
      return {};
    }
  }

  function persistMistakes() {
    try {
      localStorage.setItem(MISTAKES_STORAGE_KEY, JSON.stringify(state.mistakes));
    } catch (_) {
      // Ignore storage quota errors
    }
  }

  function recordMistake(question) {
    const existing = state.mistakes[question.id];
    state.mistakes[question.id] = {
      id: question.id,
      classId: question._classId,
      className: question._className,
      chapterId: question._chapterId,
      chapterTitle: question._chapterTitle,
      chapterFile: question._chapterFile,
      wrongCount: existing ? (existing.wrongCount || 1) + 1 : 1,
      lastMissedAt: Date.now()
    };
    persistMistakes();
  }

  function removeMistake(questionId) {
    if (state.mistakes[questionId]) {
      delete state.mistakes[questionId];
      persistMistakes();
      return true;
    }
    return false;
  }

  function getMistakeEntries(classId = null) {
    const entries = Object.values(state.mistakes);
    const filtered = classId
      ? entries.filter((item) => item.classId === classId)
      : entries;
    return filtered.sort((a, b) => (b.lastMissedAt || 0) - (a.lastMissedAt || 0));
  }

  // -------------------- Data Loading --------------------
  async function fetchJson(url) {
    const response = await fetch(url, { cache: 'no-cache' });
    if (!response.ok) {
      throw new Error(`HTTP ${response.status} loading ${url}`);
    }
    return response.json();
  }

  async function loadManifest() {
    showStatus('Loading question bank…', 'info');
    try {
      const data = await fetchJson(MANIFEST_URL);
      if (!data || !Array.isArray(data.classes)) {
        throw new Error('Invalid manifest.json format: missing "classes" array.');
      }
      state.manifest = data;
      hideStatus();
      renderHome();
    } catch (err) {
      const isFileProto = window.location.protocol === 'file:';
      const hint = isFileProto
        ? ' Tip: Browsers block fetch() on file:// URLs. Run "python -m http.server 8000" in this folder and open http://localhost:8000.'
        : '';
      showStatus(`Could not load ${MANIFEST_URL} (${err.message}).${hint}`, 'error');
    }
  }

  async function loadChapterQuestions(cls, chapter) {
    if (state.chapterCache.has(chapter.file)) {
      return state.chapterCache.get(chapter.file);
    }

    const rawList = await fetchJson(chapter.file);
    if (!Array.isArray(rawList)) {
      throw new Error(`Chapter file ${chapter.file} must contain a JSON array.`);
    }

    const enriched = rawList.map((q, idx) => ({
      ...q,
      id: q.id || `${chapter.id}_q${q.qNum || idx + 1}`,
      _classId: cls.id,
      _className: cls.name,
      _chapterId: chapter.id,
      _chapterTitle: chapter.title,
      _chapterFile: chapter.file
    }));

    state.chapterCache.set(chapter.file, enriched);
    return enriched;
  }

  async function loadChaptersPool(pairs) {
    showStatus('Loading questions…', 'info');
    try {
      const chunks = await Promise.all(
        pairs.map(({ cls, chapter }) => loadChapterQuestions(cls, chapter))
      );
      hideStatus();
      return chunks.flat();
    } catch (err) {
      showStatus(`Failed to load questions: ${err.message}`, 'error');
      return null;
    }
  }

  function findChapterByFile(file) {
    if (!state.manifest) return null;
    for (const cls of state.manifest.classes) {
      for (const chapter of cls.chapters || []) {
        if (chapter.file === file) {
          return { cls, chapter };
        }
      }
    }
    return null;
  }

  // -------------------- View Switching --------------------
  function switchView(name) {
    Object.entries(views).forEach(([key, el]) => {
      el.classList.toggle('active', key === name);
    });
    state.currentView = name;
    window.scrollTo({ top: 0, behavior: 'instant' });
  }

  // -------------------- Home View --------------------
  function renderHome() {
    if (!state.manifest) return;

    const classes = state.manifest.classes || [];
    let totalQuestions = 0;
    let totalChapters = 0;

    for (const cls of classes) {
      for (const ch of cls.chapters || []) {
        totalChapters += 1;
        totalQuestions += Number(ch.count) || 0;
      }
    }

    const totalMistakes = getMistakeEntries().length;

    $('home-total-badge').textContent = `${totalQuestions.toLocaleString()} MCQs`;
    $('grand-mix-meta').textContent =
      `${totalQuestions.toLocaleString()} MCQs across ${pluralize(classes.length, 'class', 'classes')} · ${pluralize(totalChapters, 'chapter')}`;
    $('home-mistakes-title').textContent = `Mistakes Bank (${totalMistakes})`;
    $('home-class-count').textContent = pluralize(classes.length, 'Class', 'Classes');

    const listEl = $('class-list');
    listEl.innerHTML = '';

    classes.forEach((cls) => {
      const chList = cls.chapters || [];
      const clsCount = chList.reduce((sum, ch) => sum + (Number(ch.count) || 0), 0);
      const clsMistakes = getMistakeEntries(cls.id).length;

      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'nav-card';
      btn.setAttribute('role', 'listitem');

      const main = document.createElement('div');
      main.className = 'nav-card-main';

      const title = document.createElement('span');
      title.className = 'nav-card-title';
      title.textContent = cls.name;

      const sub = document.createElement('span');
      sub.className = 'nav-card-sub';
      sub.textContent = `${pluralize(chList.length, 'Chapter')} · ${clsCount.toLocaleString()} MCQs`;

      main.append(title, sub);

      const right = document.createElement('div');
      right.className = 'nav-card-right';

      if (clsMistakes > 0) {
        const mPill = document.createElement('span');
        mPill.className = 'pill pill-amber';
        mPill.textContent = `${clsMistakes} missed`;
        right.appendChild(mPill);
      }

      const chev = document.createElement('span');
      chev.className = 'chevron';
      chev.setAttribute('aria-hidden', 'true');
      chev.textContent = '›';
      right.appendChild(chev);

      btn.append(main, right);
      btn.addEventListener('click', () => openClassView(cls.id));
      listEl.appendChild(btn);
    });
  }

  // -------------------- Class View --------------------
  function openClassView(classId) {
    state.selectedClassId = classId;
    renderClassView();
    switchView('class');
  }

  function getSelectedClass() {
    if (!state.manifest) return null;
    return state.manifest.classes.find((c) => c.id === state.selectedClassId) || null;
  }

  function renderClassView() {
    const cls = getSelectedClass();
    if (!cls) {
      switchView('home');
      return;
    }

    const chapters = cls.chapters || [];
    const totalCount = chapters.reduce((sum, ch) => sum + (Number(ch.count) || 0), 0);
    const classMistakes = getMistakeEntries(cls.id).length;

    $('class-screen-title').textContent = cls.name;
    $('class-screen-subtitle').textContent =
      `${pluralize(chapters.length, 'Chapter')} · ${totalCount.toLocaleString()} MCQs`;

    $('class-mix-title').textContent = `Random Mix (All ${cls.name} Chapters)`;
    $('class-mix-meta').textContent = `Shuffled from all ${totalCount.toLocaleString()} ${cls.name} MCQs`;
    $('class-mistakes-title').textContent = `${cls.name} Mistakes (${classMistakes})`;
    $('class-chapter-count').textContent = pluralize(chapters.length, 'Chapter');

    const listEl = $('chapter-list');
    listEl.innerHTML = '';

    chapters.forEach((chapter) => {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'nav-card';
      btn.setAttribute('role', 'listitem');

      const main = document.createElement('div');
      main.className = 'nav-card-main';

      const title = document.createElement('span');
      title.className = 'nav-card-title';
      title.textContent = chapter.title;

      const sub = document.createElement('span');
      sub.className = 'nav-card-sub';
      sub.textContent = 'Chapter Practice · Shuffled';

      main.append(title, sub);

      const right = document.createElement('div');
      right.className = 'nav-card-right';

      const badge = document.createElement('span');
      badge.className = 'count-badge';
      badge.textContent = `${Number(chapter.count || 0).toLocaleString()} Qs`;

      const chev = document.createElement('span');
      chev.className = 'chevron';
      chev.setAttribute('aria-hidden', 'true');
      chev.textContent = '›';

      right.append(badge, chev);
      btn.append(main, right);

      btn.addEventListener('click', async () => {
        const pool = await loadChaptersPool([{ cls, chapter }]);
        if (!pool || pool.length === 0) return;
        openSessionPicker({
          title: chapter.title,
          subtitle: cls.name,
          pool,
          returnView: 'class',
          isRedoMode: false
        });
      });

      listEl.appendChild(btn);
    });
  }

  // -------------------- Session Size Picker --------------------
  function openSessionPicker({ title, subtitle, pool, returnView, isRedoMode = false }) {
    state.picker = { title, subtitle, pool, returnView, isRedoMode };

    const total = pool.length;
    $('picker-title').textContent = title;
    $('picker-subtitle').textContent = subtitle;
    $('picker-pool-count').textContent = pluralize(total, 'Question');

    const presets = getSessionSizePresets(total);
    const gridEl = $('picker-grid');
    gridEl.innerHTML = '';

    if (presets.length === 0) {
      gridEl.classList.add('hidden');
    } else {
      gridEl.classList.remove('hidden');
      presets.forEach((size) => {
        const btn = document.createElement('button');
        btn.type = 'button';
        btn.className = 'size-btn';
        btn.textContent = String(size);
        btn.addEventListener('click', () => startQuizSession(size));
        gridEl.appendChild(btn);
      });
    }

    const allBtn = $('btn-picker-all');
    allBtn.textContent = `All (${total.toLocaleString()})`;
    allBtn.onclick = () => startQuizSession(total);

    switchView('picker');
  }

  // -------------------- Quiz Engine --------------------
  function startQuizSession(requestedSize, overrideConfig = null) {
    const cfg = overrideConfig || state.picker;
    const pool = cfg.pool;
    if (!pool || pool.length === 0) return;

    const size = Math.min(requestedSize, pool.length);
    // Fisher-Yates shuffle entire pool, take `size`, and smart-shuffle options per question
    const selected = fisherYatesShuffle(pool).slice(0, size).map(prepareQuestion);

    state.quiz = {
      title: cfg.title,
      subtitle: cfg.subtitle,
      pool,
      sessionSize: size,
      questions: selected,
      index: 0,
      score: 0,
      answered: false,
      isRedoMode: Boolean(cfg.isRedoMode),
      missedThisSession: [],
      clearedThisSession: 0,
      returnView: cfg.returnView
    };

    renderCurrentQuestion();
    switchView('quiz');
  }

  function renderCurrentQuestion() {
    const qz = state.quiz;
    const q = qz.questions[qz.index];
    const total = qz.questions.length;

    qz.answered = false;

    $('quiz-progress-text').textContent = `Q ${qz.index + 1} / ${total}`;
    $('quiz-score-pill').textContent = `Score: ${qz.score}`;
    $('quiz-source-tag').textContent = `${q._className} · ${q._chapterTitle}`;
    $('quiz-mode-badge').classList.toggle('hidden', !qz.isRedoMode);

    const pct = ((qz.index) / total) * 100;
    $('quiz-progress-bar').style.width = `${pct}%`;

    const qTextEl = $('quiz-question-text');
    qTextEl.textContent = q.question;

    const optionsEl = $('quiz-options');
    optionsEl.innerHTML = '';

    q.displayOptions.forEach((optText, idx) => {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'option-btn';
      btn.dataset.index = String(idx);

      const letter = document.createElement('span');
      letter.className = 'option-letter';
      letter.textContent = LETTERS[idx] || String(idx + 1);

      const text = document.createElement('span');
      text.className = 'option-text';
      text.textContent = optText;

      const icon = document.createElement('span');
      icon.className = 'option-icon';
      icon.setAttribute('aria-hidden', 'true');

      btn.append(letter, text, icon);
      btn.addEventListener('click', () => handleOptionSelect(idx));
      optionsEl.appendChild(btn);
    });

    // Reset reason & next footer
    const reasonBox = $('quiz-reason-box');
    reasonBox.className = 'reason-box hidden';
    $('quiz-reason-text').textContent = '';
    $('quiz-mistake-status').className = 'reason-status hidden';
    $('quiz-footer').classList.add('hidden');

    // Render KaTeX math in question and options
    renderMath(qTextEl);
    renderMath(optionsEl);

    // Scroll question area cleanly to top for the new question
    const scrollArea = $('quiz-scroll-area');
    if (scrollArea) scrollArea.scrollTop = 0;
  }

  function handleOptionSelect(selectedIdx) {
    const qz = state.quiz;
    if (qz.answered) return;
    qz.answered = true;

    const q = qz.questions[qz.index];
    const correctIdx = q.displayAnswerIndex;
    const isCorrect = selectedIdx === correctIdx;

    // Lock and style all option buttons immediately
    const buttons = $('quiz-options').querySelectorAll('.option-btn');
    buttons.forEach((btn, idx) => {
      btn.disabled = true;
      const icon = btn.querySelector('.option-icon');

      if (idx === correctIdx) {
        btn.classList.add('is-correct');
        icon.textContent = '✓';
      } else if (idx === selectedIdx && !isCorrect) {
        btn.classList.add('is-wrong');
        icon.textContent = '✕';
      } else {
        btn.classList.add('is-dimmed');
      }
    });

    // Update score & Mistakes Bank
    const statusBadge = $('quiz-mistake-status');
    if (isCorrect) {
      qz.score += 1;
      $('quiz-score-pill').textContent = `Score: ${qz.score}`;

      if (qz.isRedoMode && removeMistake(q.id)) {
        qz.clearedThisSession += 1;
        statusBadge.textContent = 'Cleared from Mistakes ✓';
        statusBadge.className = 'reason-status cleared';
      } else {
        statusBadge.className = 'reason-status hidden';
      }
    } else {
      recordMistake(q);
      // Keep original unshuffled question object for session review/redo
      if (!qz.missedThisSession.some((m) => m.id === q.id)) {
        qz.missedThisSession.push(q);
      }
      statusBadge.textContent = 'Saved to Mistakes';
      statusBadge.className = 'reason-status saved';
    }

    // Update progress bar to reflect completed question
    const pct = ((qz.index + 1) / qz.questions.length) * 100;
    $('quiz-progress-bar').style.width = `${pct}%`;

    // Show Reason / Shortest Method box immediately
    const reasonBox = $('quiz-reason-box');
    const reasonText = $('quiz-reason-text');
    reasonText.textContent = q.reason || 'No reason provided for this question.';
    reasonBox.className = `reason-box ${isCorrect ? 'reason-correct' : 'reason-wrong'}`;
    renderMath(reasonText);

    // Show bottom Next / Finish button
    const isLast = qz.index === qz.questions.length - 1;
    const nextBtn = $('btn-quiz-next');
    nextBtn.textContent = isLast ? 'Finish & See Results →' : 'Next →';
    $('quiz-footer').classList.remove('hidden');

    // Gently ensure reason box is visible on short screens
    requestAnimationFrame(() => {
      reasonBox.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
    });
  }

  function advanceQuiz() {
    const qz = state.quiz;
    if (!qz.answered) return;

    if (qz.index < qz.questions.length - 1) {
      qz.index += 1;
      renderCurrentQuestion();
    } else {
      showResults();
    }
  }

  // -------------------- Results View --------------------
  function showResults() {
    const qz = state.quiz;
    const total = qz.questions.length;
    const correct = qz.score;
    const wrong = total - correct;
    const accuracy = total > 0 ? Math.round((correct / total) * 100) : 0;

    $('results-subtitle').textContent = qz.subtitle ? `${qz.subtitle} · ${qz.title}` : qz.title;
    $('results-accuracy').textContent = `${accuracy}%`;
    $('results-score-big').textContent = `${correct} / ${total}`;
    $('results-correct-count').textContent = String(correct);
    $('results-wrong-count').textContent = String(wrong);

    // Cleared mistakes chip (Redo Mode)
    const clearedChip = $('results-cleared-chip');
    if (qz.isRedoMode) {
      clearedChip.classList.remove('hidden');
      $('results-cleared-count').textContent = String(qz.clearedThisSession);
    } else {
      clearedChip.classList.add('hidden');
    }

    // Ring animation
    const circumference = 2 * Math.PI * 52; // ~326.73
    const ring = $('results-ring-fg');
    ring.style.stroke = accuracy >= 80 ? 'var(--correct)' : accuracy >= 50 ? 'var(--accent)' : 'var(--amber)';
    ring.style.strokeDashoffset = String(circumference);
    requestAnimationFrame(() => {
      ring.style.strokeDashoffset = String(circumference * (1 - accuracy / 100));
    });

    // Concise feedback message
    let msg = '';
    if (qz.isRedoMode && wrong === 0) {
      msg = `All ${qz.clearedThisSession} reviewed mistake${qz.clearedThisSession === 1 ? '' : 's'} cleared from your Mistakes Bank!`;
    } else if (accuracy === 100) {
      msg = 'Perfect score! Every question nailed.';
    } else if (accuracy >= 80) {
      msg = 'Strong run! Review the few missed questions to lock in 100%.';
    } else if (accuracy >= 50) {
      msg = 'Solid progress. Use Mistakes Review to master the tricky ones.';
    } else {
      msg = 'Great practice — missed questions are saved in your Mistakes Bank.';
    }
    $('results-message').textContent = msg;

    // Review / Redo Mistakes button if any were missed in this session
    const mistakesBtn = $('btn-results-mistakes');
    const missedCount = qz.missedThisSession.length;
    if (missedCount > 0) {
      mistakesBtn.classList.remove('hidden');
      mistakesBtn.textContent = `Review / Redo Mistakes (${missedCount})`;
    } else {
      mistakesBtn.classList.add('hidden');
    }

    // Practice Again button (hide if Redo Mode cleared everything)
    const againBtn = $('btn-results-again');
    againBtn.classList.toggle('hidden', qz.isRedoMode && missedCount === 0);

    const backBtn = $('btn-results-back');
    backBtn.textContent = qz.returnView === 'class' ? `Back to ${getSelectedClass()?.name || 'Class'}` : 'Back to Home';

    switchView('results');
  }

  // -------------------- Mistakes Review Mode --------------------
  async function openMistakesView({ scope, classId = null, sessionQuestions = [], title, returnView }) {
    state.mistakesContext = {
      scope,
      classId,
      sessionQuestions,
      title,
      returnView,
      resolvedQuestions: []
    };

    let resolved = [];

    if (scope === 'session') {
      resolved = sessionQuestions.map((q) => ({
        ...q,
        _wrongCount: state.mistakes[q.id]?.wrongCount || 1
      }));
    } else {
      const entries = getMistakeEntries(scope === 'class' ? classId : null);
      if (entries.length > 0) {
        // Load only the chapter JSON files referenced by saved mistakes
        const uniqueFiles = [...new Set(entries.map((e) => e.chapterFile).filter(Boolean))];
        const pairs = uniqueFiles.map(findChapterByFile).filter(Boolean);

        const loadedPool = await loadChaptersPool(pairs);
        if (loadedPool === null) return;

        const byId = new Map(loadedPool.map((q) => [q.id, q]));
        for (const entry of entries) {
          const q = byId.get(entry.id);
          if (q) {
            resolved.push({
              ...q,
              _wrongCount: entry.wrongCount || 1
            });
          }
        }
      }
    }

    state.mistakesContext.resolvedQuestions = resolved;
    renderMistakesView();
    switchView('mistakes');
  }

  function renderMistakesView() {
    const ctx = state.mistakesContext;
    const list = ctx.resolvedQuestions;

    $('mistakes-title').textContent = ctx.title;
    $('mistakes-subtitle').textContent = `${pluralize(list.length, 'mistake')} to review`;

    const toolbar = $('mistakes-toolbar');
    const listEl = $('mistakes-list');
    listEl.innerHTML = '';

    if (list.length === 0) {
      toolbar.classList.add('hidden');

      const empty = document.createElement('div');
      empty.className = 'empty-state';
      empty.innerHTML = `
        <div class="empty-icon" aria-hidden="true">✓</div>
        <h3 class="empty-title">No Mistakes Saved</h3>
        <p class="empty-desc">Wrong answers during any quiz are automatically saved here so you can review and redo them.</p>
      `;
      listEl.appendChild(empty);
      return;
    }

    toolbar.classList.remove('hidden');
    $('btn-mistakes-redo').textContent = `Redo Mistakes as Quiz (${list.length})`;
    $('btn-mistakes-clear').classList.toggle('hidden', ctx.scope === 'session');

    list.forEach((q) => {
      const card = document.createElement('article');
      card.className = 'mistake-card';

      // Top metadata row
      const top = document.createElement('div');
      top.className = 'mistake-card-top';

      const metaLeft = document.createElement('div');
      metaLeft.className = 'mistake-meta-left';

      const tag = document.createElement('span');
      tag.className = 'source-tag';
      tag.textContent = `${q._className} · ${q._chapterTitle}`;
      metaLeft.appendChild(tag);

      if (q._wrongCount > 1) {
        const countPill = document.createElement('span');
        countPill.className = 'pill pill-amber';
        countPill.textContent = `Missed ×${q._wrongCount}`;
        metaLeft.appendChild(countPill);
      }

      const removeBtn = document.createElement('button');
      removeBtn.type = 'button';
      removeBtn.className = 'btn-remove-mistake';
      removeBtn.textContent = '✓ Got it';
      removeBtn.setAttribute('aria-label', 'Remove from Mistakes Bank');
      removeBtn.addEventListener('click', () => {
        removeMistake(q.id);
        ctx.resolvedQuestions = ctx.resolvedQuestions.filter((item) => item.id !== q.id);
        renderMistakesView();
      });

      top.append(metaLeft, removeBtn);

      // Question text
      const qEl = document.createElement('div');
      qEl.className = 'mistake-question';
      qEl.textContent = q.question;

      // Options with correct answer highlighted
      const optsEl = document.createElement('div');
      optsEl.className = 'mistake-options';
      (q.options || []).forEach((optText, idx) => {
        const row = document.createElement('div');
        const isAns = idx === Number(q.answerIndex);
        row.className = `mistake-opt${isAns ? ' is-answer' : ''}`;

        const letter = document.createElement('span');
        letter.className = 'mistake-opt-letter';
        letter.textContent = `${LETTERS[idx] || idx + 1})`;

        const text = document.createElement('span');
        text.textContent = isAns ? `${optText}  ✓` : optText;

        row.append(letter, text);
        optsEl.appendChild(row);
      });

      // Reason box
      const reasonEl = document.createElement('div');
      reasonEl.className = 'mistake-reason';
      const label = document.createElement('strong');
      label.textContent = 'Shortest Method / Reason';
      const body = document.createElement('span');
      body.textContent = q.reason || 'No reason provided.';
      reasonEl.append(label, body);

      card.append(top, qEl, optsEl, reasonEl);
      listEl.appendChild(card);
    });

    renderMath(listEl);
  }

  // -------------------- Modal Helper --------------------
  function openModal({ title, body, confirmText = 'Confirm', onConfirm }) {
    $('modal-title').textContent = title;
    $('modal-body').textContent = body;
    $('btn-modal-confirm').textContent = confirmText;
    state.modalConfirmFn = onConfirm;
    $('modal-backdrop').classList.remove('hidden');
  }

  function closeModal() {
    $('modal-backdrop').classList.add('hidden');
    state.modalConfirmFn = null;
  }

  // -------------------- Event Wiring --------------------
  function wireEvents() {
    // Home: Grand Mix (All Classes)
    $('btn-grand-mix').addEventListener('click', async () => {
      if (!state.manifest) return;
      const allPairs = [];
      for (const cls of state.manifest.classes || []) {
        for (const chapter of cls.chapters || []) {
          allPairs.push({ cls, chapter });
        }
      }
      if (allPairs.length === 0) return;

      const pool = await loadChaptersPool(allPairs);
      if (!pool || pool.length === 0) return;

      openSessionPicker({
        title: 'Grand Mix (All Classes)',
        subtitle: `${pluralize(state.manifest.classes.length, 'Class', 'Classes')} Combined`,
        pool,
        returnView: 'home',
        isRedoMode: false
      });
    });

    // Home: Mistakes Bank
    $('btn-home-mistakes').addEventListener('click', () => {
      openMistakesView({
        scope: 'all',
        title: 'Mistakes Bank',
        returnView: 'home'
      });
    });

    // Class Screen: Back
    $('btn-class-back').addEventListener('click', () => {
      renderHome();
      switchView('home');
    });

    // Class Screen: Random Mix
    $('btn-class-mix').addEventListener('click', async () => {
      const cls = getSelectedClass();
      if (!cls || !cls.chapters?.length) return;

      const pairs = cls.chapters.map((chapter) => ({ cls, chapter }));
      const pool = await loadChaptersPool(pairs);
      if (!pool || pool.length === 0) return;

      openSessionPicker({
        title: `Random Mix (${cls.name})`,
        subtitle: `All ${pluralize(cls.chapters.length, 'Chapter')}`,
        pool,
        returnView: 'class',
        isRedoMode: false
      });
    });

    // Class Screen: Class Mistakes
    $('btn-class-mistakes').addEventListener('click', () => {
      const cls = getSelectedClass();
      if (!cls) return;
      openMistakesView({
        scope: 'class',
        classId: cls.id,
        title: `${cls.name} Mistakes`,
        returnView: 'class'
      });
    });

    // Picker: Back
    $('btn-picker-back').addEventListener('click', () => {
      const target = state.picker.returnView;
      if (target === 'class') {
        renderClassView();
        switchView('class');
      } else if (target === 'mistakes') {
        renderMistakesView();
        switchView('mistakes');
      } else {
        renderHome();
        switchView('home');
      }
    });

    // Quiz: Exit
    $('btn-quiz-exit').addEventListener('click', () => {
      const qz = state.quiz;
      const doExit = () => {
        if (qz.returnView === 'class') {
          renderClassView();
          switchView('class');
        } else {
          renderHome();
          switchView('home');
        }
      };

      if (qz.index > 0 || qz.answered) {
        openModal({
          title: 'Leave current quiz?',
          body: 'Your progress in this session will not be saved, though any missed answers are already stored in your Mistakes Bank.',
          confirmText: 'Leave Quiz',
          onConfirm: doExit
        });
      } else {
        doExit();
      }
    });

    // Quiz: Next
    $('btn-quiz-next').addEventListener('click', advanceQuiz);

    // Results: Home icon
    $('btn-results-home').addEventListener('click', () => {
      renderHome();
      switchView('home');
    });

    // Results: Review / Redo Mistakes
    $('btn-results-mistakes').addEventListener('click', () => {
      const qz = state.quiz;
      openMistakesView({
        scope: 'session',
        sessionQuestions: qz.missedThisSession.slice(),
        title: 'Session Mistakes',
        returnView: qz.returnView
      });
    });

    // Results: Practice Again
    $('btn-results-again').addEventListener('click', () => {
      const qz = state.quiz;
      startQuizSession(qz.sessionSize, {
        title: qz.title,
        subtitle: qz.subtitle,
        pool: qz.isRedoMode ? qz.missedThisSession.slice() : qz.pool,
        returnView: qz.returnView,
        isRedoMode: qz.isRedoMode
      });
    });

    // Results: Done / Back
    $('btn-results-back').addEventListener('click', () => {
      if (state.quiz.returnView === 'class') {
        renderClassView();
        switchView('class');
      } else {
        renderHome();
        switchView('home');
      }
    });

    // Mistakes: Back
    $('btn-mistakes-back').addEventListener('click', () => {
      if (state.mistakesContext.returnView === 'class') {
        renderClassView();
        switchView('class');
      } else {
        renderHome();
        switchView('home');
      }
    });

    // Mistakes: Redo as Quiz
    $('btn-mistakes-redo').addEventListener('click', () => {
      const ctx = state.mistakesContext;
      const pool = ctx.resolvedQuestions.slice();
      if (pool.length === 0) return;

      // If more than 10 mistakes, let user pick session size; otherwise start immediately
      if (pool.length > 10) {
        openSessionPicker({
          title: `Redo: ${ctx.title}`,
          subtitle: 'Correct answers are auto-removed from Mistakes Bank',
          pool,
          returnView: 'mistakes',
          isRedoMode: true
        });
      } else {
        startQuizSession(pool.length, {
          title: `Redo: ${ctx.title}`,
          subtitle: 'Mistakes Redo Mode',
          pool,
          returnView: ctx.returnView,
          isRedoMode: true
        });
      }
    });

    // Mistakes: Clear Shown
    $('btn-mistakes-clear').addEventListener('click', () => {
      const ctx = state.mistakesContext;
      const count = ctx.resolvedQuestions.length;
      if (count === 0) return;

      openModal({
        title: `Clear ${count} mistake${count === 1 ? '' : 's'}?`,
        body: `This will remove ${count === 1 ? 'this mistake' : `all ${count} listed mistakes`} from your Mistakes Bank.`,
        confirmText: 'Clear',
        onConfirm: () => {
          ctx.resolvedQuestions.forEach((q) => removeMistake(q.id));
          ctx.resolvedQuestions = [];
          renderMistakesView();
        }
      });
    });

    // Modal controls
    $('btn-modal-cancel').addEventListener('click', closeModal);
    $('modal-backdrop').addEventListener('click', (e) => {
      if (e.target === $('modal-backdrop')) closeModal();
    });
    $('btn-modal-confirm').addEventListener('click', () => {
      const fn = state.modalConfirmFn;
      closeModal();
      if (typeof fn === 'function') fn();
    });

    // Desktop keyboard shortcuts inside Quiz view
    document.addEventListener('keydown', (e) => {
      if (!$('modal-backdrop').classList.contains('hidden')) {
        if (e.key === 'Escape') closeModal();
        return;
      }
      if (state.currentView !== 'quiz') return;

      const key = e.key.toLowerCase();
      if (!state.quiz.answered) {
        const map = { '1': 0, '2': 1, '3': 2, '4': 3, a: 0, b: 1, c: 2, d: 3 };
        if (key in map) {
          e.preventDefault();
          handleOptionSelect(map[key]);
        }
      } else if (key === 'enter' || key === ' ' || key === 'arrowright') {
        e.preventDefault();
        advanceQuiz();
      }
    });

    // Re-render KaTeX once deferred scripts finish loading
    window.addEventListener('load', () => {
      renderMath($('app'));
    });
  }

  // -------------------- Boot --------------------
  wireEvents();
  loadManifest();
})();
