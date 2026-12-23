/* M39 interaction; optional durable actions cross the M41 event port. */
(() => {
  document.querySelectorAll("[data-vocab-practice]").forEach((root) => {
    if (root.dataset.vocabReady) return;
    const labels = JSON.parse(root.dataset.vocabLabels);
    const cards = [...root.querySelectorAll("[data-vocab-card]")].map((item) => ({
      key: item.dataset.key,
      front: item.dataset.front,
      sub: item.dataset.sub,
      back: item.dataset.back,
    }));
    const status = root.querySelector("[data-vocab-status]");
    const browseControls = root.querySelector("[data-vocab-browse-controls]");
    const practiceControls = root.querySelector("[data-vocab-practice-controls]");
    const summary = root.querySelector("[data-vocab-summary]");
    const browseFace = root.querySelector("[data-vocab-browse-face]");
    const roundFace = root.querySelector("[data-vocab-round-face]");
    const browseFront = root.querySelector("[data-vocab-browse-front]");
    const browseSub = root.querySelector("[data-vocab-sub]");
    const browseBack = root.querySelector("[data-vocab-back]");
    const browseShow = root.querySelector('[data-vocab-browse-show]');
    const previous = root.querySelector("[data-vocab-previous]");
    const next = root.querySelector("[data-vocab-next]");
    const start = root.querySelector("[data-vocab-start]");
    const reveal = root.querySelector("[data-vocab-reveal]");
    const roundSub = root.querySelector("[data-vocab-round-sub]");
    const roundBack = root.querySelector("[data-vocab-round-back]");
    const show = root.querySelector("[data-vocab-show]");
    const skip = root.querySelector("[data-vocab-skip]");
    const advance = root.querySelector("[data-vocab-advance]");
    const result = root.querySelector("[data-vocab-result]");
    const repeat = root.querySelector("[data-vocab-repeat]");
    const restart = root.querySelector("[data-vocab-restart]");
    const remember = root.querySelector("[data-vocab-remember]");
    if (!cards.length || !status || !browseControls || !practiceControls || !summary
        || !browseFace || !roundFace || !browseFront || !browseSub
        || !browseBack || !browseShow
        || !previous || !next || !start || !reveal
        || !roundSub || !roundBack || !show || !skip || !advance || !result
        || !repeat || !restart) return;

    root.dataset.vocabReady = "true";
    const reviewMode = root.hasAttribute('data-vocab-review');
    const recordAction = root.dataset.vocabContext
      ? window.vocabularyActionStore(root, labels) : () => {};
    const shuffle = (items) => {
      const copy = [...items];
      for (let index = copy.length - 1; index > 0; index -= 1) {
        const other = Math.floor(Math.random() * (index + 1));
        [copy[index], copy[other]] = [copy[other], copy[index]];
      }
      return copy;
    };
    let browseIndex = 0;
    let visited = cards.map(() => false);
    let round = [];
    let roundIndex = 0;
    let viewed = 0;
    let skipped = [];
    let browseRevealed = false;

    const concealBack = (element, concealed) => {
      element.classList.toggle('vocab-concealed', concealed);
      element.setAttribute('aria-hidden', String(concealed));
    };

    const updateBrowse = () => {
      const card = cards[browseIndex];
      browseRevealed = false;
      browseFront.textContent = card.front;
      browseSub.textContent = card.sub;
      browseBack.textContent = card.back;
      concealBack(browseBack, true);
      browseShow.disabled = false;
      browseFront.setAttribute('aria-label',
        labels.reveal_label.replace('{front}', () => card.front));
      status.textContent = `${labels.browse}：${browseIndex + 1} / ${cards.length}`;
      previous.disabled = browseIndex === 0;
      next.disabled = false;
      start.disabled = !visited.every(Boolean);
    };
    const revealBrowseBack = () => {
      if (browseRevealed) return;
      browseRevealed = true;
      visited[browseIndex] = true;
      concealBack(browseBack, false);
      browseShow.disabled = true;
      next.disabled = browseIndex === cards.length - 1;
      start.disabled = !visited.every(Boolean);
      recordAction(cards[browseIndex].key, 'revealed');
    };
    const showRoundCard = () => {
      if (roundIndex >= round.length) {
        finishRound();
        return;
      }
      const card = round[roundIndex];
      reveal.textContent = card.front;
      reveal.setAttribute('aria-label', labels.reveal_label.replace('{front}', () => card.front));
      reveal.dataset.revealed = "false";
      show.hidden = false;
      show.disabled = false;
      skip.hidden = false;
      advance.hidden = false;
      if (remember) remember.disabled = false;
      roundSub.textContent = card.sub;
      roundBack.textContent = card.back;
      concealBack(roundBack, true);
      const phase = reviewMode ? labels.review : labels.round;
      status.textContent = `${phase}：${roundIndex + 1} / ${round.length}`;
    };
    const moveNext = (wasSkipped) => {
      if (wasSkipped) {
        skipped.push(round[roundIndex]);
        recordAction(round[roundIndex].key, 'skipped');
      }
      roundIndex += 1;
      showRoundCard();
    };
    const finishRound = () => {
      practiceControls.hidden = true;
      roundFace.hidden = true;
      summary.hidden = false;
      start.hidden = reviewMode;
      result.textContent = labels.result.replace('{viewed}', viewed)
        .replace('{skipped}', skipped.length);
      repeat.disabled = skipped.length === 0;
      status.textContent = labels.complete;
    };
    const beginRound = (items) => {
      round = reviewMode ? [...items] : shuffle(items);
      roundIndex = 0;
      viewed = 0;
      skipped = [];
      browseControls.hidden = true;
      browseFace.hidden = true;
      roundFace.hidden = false;
      practiceControls.hidden = false;
      summary.hidden = true;
      start.hidden = true;
      showRoundCard();
    };

    previous.addEventListener("click", () => {
      if (browseIndex > 0) { browseIndex -= 1; updateBrowse(); }
    });
    next.addEventListener("click", () => {
      if (!browseRevealed) { revealBrowseBack(); return; }
      if (browseIndex < cards.length - 1) { browseIndex += 1; updateBrowse(); }
    });
    browseFront.addEventListener('click', revealBrowseBack);
    browseShow.addEventListener('click', revealBrowseBack);
    start.addEventListener("click", () => {
      if (start.disabled) return;
      beginRound(cards);
    });
    const revealBack = () => {
      if (reveal.dataset.revealed === "true") return;
      const card = round[roundIndex];
      reveal.dataset.revealed = "true";
      roundSub.textContent = card.sub;
      roundBack.textContent = card.back;
      concealBack(roundBack, false);
      show.disabled = true;
      viewed += 1;
      if (remember) remember.disabled = true;
      recordAction(card.key, 'revealed');
    };
    reveal.addEventListener("click", revealBack);
    show.addEventListener("click", revealBack);
    advance.addEventListener("click", () => {
      if (reveal.dataset.revealed !== 'true') { revealBack(); return; }
      moveNext(false);
    });
    skip.addEventListener("click", () => moveNext(true));
    if (remember) remember.addEventListener('click', () => {
      if (reveal.dataset.revealed === 'true') return;
      recordAction(round[roundIndex].key, 'remembered');
      // User 2026-10-18: keep this card visible so recall can be checked against its back.
      revealBack();
    });
    repeat.addEventListener("click", () => {
      if (skipped.length) beginRound(skipped);
    });
    restart.addEventListener("click", () => {
      if (reviewMode) { beginRound(cards); return; }
      browseIndex = 0;
      visited = cards.map(() => false);
      summary.hidden = true;
      practiceControls.hidden = true;
      browseControls.hidden = false;
      browseFace.hidden = false;
      roundFace.hidden = true;
      start.hidden = false;
      updateBrowse();
    });

    if (reviewMode) beginRound(cards);
    else { browseControls.hidden = false; updateBrowse(); }
  });
})();
