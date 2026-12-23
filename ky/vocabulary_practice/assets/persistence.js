/* M39 transport to M41; see contracts/vocabulary_review.md. */
(() => {
  if (window.vocabularyActionStore) return;
  const stores = new Map();
  window.vocabularyActionStore = (root, labels) => {
    const context = JSON.parse(root.dataset.vocabContext);
    const key = `kaoyan-vocabulary-pending:${context.storage_key}`;
    const status = root.querySelector('[data-vocab-save-status]');
    const retry = root.querySelector('[data-vocab-save-retry]');
    if (!stores.has(key)) {
      let pending = [];
      let running = false;
      let durable = true;
      const listeners = [];
      const notify = (label, failed = false) => {
        listeners.forEach((listener) => listener(label, failed));
      };
      try {
        for (let index = 0; index < localStorage.length; index += 1) {
          const storedKey = localStorage.key(index);
          if (storedKey.startsWith(key + ':')) {
            pending.push(JSON.parse(localStorage.getItem(storedKey)));
          }
        }
      }
      catch (error) { durable = false; }
      const persist = () => {
        try {
          pending.forEach((item) => {
            localStorage.setItem(key + ':' + item.event_id, JSON.stringify(item));
          });
          durable = true;
        } catch (error) { durable = false; }
      };
      const flush = async () => {
        if (running || !pending.length) return;
        running = true;
        try {
          while (pending.length) {
            notify('save_pending');
            const controller = new AbortController();
            const timeout = setTimeout(() => controller.abort(), 15000);
            let response;
            try {
              response = await fetch('/vocabulary/event', {
                method: 'POST', body: new URLSearchParams(pending[0]), signal: controller.signal,
              });
            } finally { clearTimeout(timeout); }
            if (!response.ok) throw new Error('save failed');
            const saved = pending.shift();
            try { localStorage.removeItem(key + ':' + saved.event_id); }
            catch (error) { /* A later duplicate retry is safe at the UUID port. */ }
            persist();
          }
          notify('save_done');
        } catch (error) {
          notify(durable ? 'save_deferred' : 'save_failed', true);
        } finally { running = false; }
      };
      window.addEventListener('online', flush);
      window.addEventListener('beforeunload', (event) => {
        if (pending.length && !durable) {
          event.preventDefault();
          event.returnValue = '';
        }
      });
      stores.set(key, {listeners, flush, add: (action) => {
        pending.push(action);
        persist();
        flush();
      }});
    }
    const store = stores.get(key);
    store.listeners.push((label, failed) => {
      status.textContent = labels[label];
      retry.hidden = !failed;
    });
    retry.addEventListener('click', store.flush);
    store.flush();
    return (cardKey, action) => {
      const {storage_key, ...fields} = context;
      // P4a-2: keep the form field so pending actions can retry unchanged.
      store.add({...fields, word: cardKey, action, event_id: crypto.randomUUID()});
    };
  };
})();
