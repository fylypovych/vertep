'use strict';

const el = (id) => document.getElementById(id);
const decimal = /^[+-]?(?:[0-9]{1,6}(?:\.[0-9]{1,8})?|\.[0-9]{1,8})$/;
const characterRef = /^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$/;
const identifier = /^[A-Za-z0-9_-]{1,128}$/;
const messages = {
  400: 'Запит некоректний.',
  401: 'Тестовий токен не прийнято. Введіть чинний токен.',
  403: 'Немає доступу до цієї операції.',
  404: 'Тестовий персонаж або екземпляр не знайдено чи недоступний.',
  409: 'Конфлікт стану. Подію не повторено автоматично.',
  413: 'Пакет перевищує дозволений розмір.',
  415: 'API очікує ZIP-пакет.',
  422: 'API відхилив дані. Перевірте пакет, параметр або зміну.',
  429: 'Забагато запитів. Спробуйте пізніше.',
};
let token = '';
let current = null;
let busy = false;
let stale = false;

class ApiError extends Error {
  constructor(status, code) {
    super(messages[status] || (status >= 500 ? 'Тестовий API недоступний.' : 'Тестовий API відхилив запит.'));
    this.status = status;
    this.code = code;
  }
}

function syncControls() {
  const locked = !token || busy;
  el('import-fields').disabled = locked;
  el('open-fields').disabled = locked;
  el('event-fields').disabled = locked || stale || !current || !Object.keys(current.state.traits).length;
  el('access-form').querySelectorAll('input, button').forEach((item) => { item.disabled = busy; });
}

function clearInstance() {
  current = null;
  stale = false;
  el('instance').hidden = true;
  ['current-id', 'current-ref', 'current-revision'].forEach((id) => { el(id).textContent = ''; });
  ['traits', 'trait', 'journal'].forEach((id) => { el(id).replaceChildren(); });
  el('journal-empty').hidden = false;
  el('delta').value = '';
}

function clearAccess() {
  token = '';
  clearInstance();
  el('token').value = '';
  el('archive').value = '';
  el('character-ref').value = '';
  el('instance-id').value = '';
  syncControls();
}

function say(text, error = false) {
  el(error ? 'error' : 'status').textContent = text;
  el(error ? 'status' : 'error').textContent = '';
}

async function request(path, { method = 'GET', body, type, status = 200 } = {}) {
  const headers = { Accept: 'application/json', Authorization: 'Bearer ' + token };
  if (type) headers['Content-Type'] = type;
  let response;
  let payload;
  try {
    response = await fetch(path, {
      method, headers, body, credentials: 'omit', cache: 'no-store', redirect: 'error',
      signal: AbortSignal.timeout(15000),
    });
    payload = await response.json().catch(() => null);
  } catch {
    throw new Error('Не вдалося отримати відповідь від локального API.');
  }
  if (!response.ok) {
    const code = (typeof payload?.error === 'string' ? payload.error : payload?.error?.code) ?? payload?.detail?.code ?? payload?.code ??
      (typeof payload?.detail === 'string' ? payload.detail : null);
    throw new ApiError(response.status, typeof code === 'string' &&
      /^[a-z][a-z_]{2,63}$/.test(code) && !token.includes(code) ? code : null);
  }
  if (response.status !== status || !validInstance(payload)) {
    throw new Error('API повернув неочікуваний формат або статус.');
  }
  return payload;
}

const object = (value) => value !== null && typeof value === 'object' && !Array.isArray(value);
const amount = (value) => typeof value === 'number' ? Number.isFinite(value) :
  typeof value === 'string' && value.length <= 64 && decimal.test(value);
const changeEntries = (changes) => Array.isArray(changes) ? changes : [changes];

function validInstance(value) {
  return object(value) && typeof value.id === 'string' && identifier.test(value.id) &&
    typeof value.character_ref === 'string' && value.character_ref.length > 0 &&
    Number.isSafeInteger(value.revision) && value.revision >= 0 &&
    object(value.state?.traits) && Object.values(value.state.traits).every((trait) =>
      object(trait) && amount(trait.value) && amount(trait.min) && amount(trait.max) &&
      typeof trait.protected === 'boolean') && Array.isArray(value.events) &&
    value.events.every((event) => object(event) && typeof event.event_id === 'string' &&
      Number.isSafeInteger(event.revision) && changeEntries(event.changes).every((change) =>
        object(change) && typeof change.trait === 'string' && amount(change.before) &&
        amount(change.after) && amount(change.applied_delta)));
}

function render(value) {
  const selected = el('trait').value;
  current = value;
  stale = false;
  el('instance-id').value = value.id;
  el('current-id').textContent = value.id;
  el('current-ref').textContent = value.character_ref;
  el('current-revision').textContent = String(value.revision);
  el('traits').replaceChildren();
  el('trait').replaceChildren();
  for (const [name, trait] of Object.entries(value.state.traits)) {
    const row = el('traits').insertRow();
    const label = document.createElement('th');
    label.scope = 'row';
    label.textContent = name;
    row.append(label);
    [trait.value, trait.min + ' – ' + trait.max, trait.protected ? 'Так' : 'Ні'].forEach((value) => {
      row.insertCell().textContent = String(value);
    });
    const option = document.createElement('option');
    option.value = name;
    option.textContent = name;
    el('trait').append(option);
  }
  if (Object.hasOwn(value.state.traits, selected)) el('trait').value = selected;
  el('journal').replaceChildren();
  el('journal-empty').hidden = value.events.length !== 0;
  for (const event of value.events) {
    const item = document.createElement('li');
    const changes = changeEntries(event.changes).map((change) =>
      change.trait + ': ' + change.before + ' → ' + change.after + ' (зміна ' + change.applied_delta + ')');
    item.textContent = 'Ревізія ' + event.revision + ' · ' + event.event_id +
      (changes.length ? ' · ' + changes.join('; ') : '');
    el('journal').append(item);
  }
  el('instance').hidden = false;
}

function instancePath(id) { return '/api/instances/' + encodeURIComponent(id); }

async function readInstance(id) {
  const value = await request(instancePath(id));
  if (value.id !== id) throw new Error('API повернув інший екземпляр.');
  return value;
}

async function run(action) {
  if (busy || !token) return;
  busy = true;
  syncControls();
  say('Виконується запит…');
  try {
    await action();
  } catch (error) {
    if (error.status === 401) clearAccess();
    else if (error.status === 403 || error.status === 404) clearInstance();
    say(error.message + (error.code ? ' Код: ' + error.code + '.' : ''), true);
  } finally {
    busy = false;
    syncControls();
  }
}

el('access-form').addEventListener('submit', (event) => {
  event.preventDefault();
  if (busy) return;
  const candidate = el('token').value.trim();
  clearAccess();
  if (!/^[\x21-\x7e]{32,256}$/.test(candidate)) {
    say('Токен: від 32 до 256 символів ASCII, без пробілів.', true);
    el('token').focus();
    return;
  }
  token = candidate;
  syncControls();
  say('Токен задано для цієї сторінки. API перевірить його при запиті.');
  el('character-ref').focus();
});

el('clear-access').addEventListener('click', () => {
  clearAccess();
  say('Доступ і вміст сторінки очищено.');
  el('token').focus();
});

el('import-form').addEventListener('submit', (event) => {
  event.preventDefault();
  const ref = el('character-ref').value.trim();
  const zip = el('archive').files[0];
  if (!characterRef.test(ref) ||
      !zip || !zip.size || !/\.zip$/i.test(zip.name)) {
    say('Вкажіть ID наявного тестового персонажа і непорожній файл .zip.', true);
    return;
  }
  void run(async () => {
    const path = '/api/instances?' + new URLSearchParams({ character_ref: ref });
    const value = await request(path, { method: 'POST', type: 'application/zip', body: zip, status: 201 });
    if (value.character_ref !== ref) throw new Error('API повернув екземпляр іншого персонажа.');
    render(value);
    el('archive').value = '';
    say('Синтетичний пакет імпортовано.');
  });
});

el('open-form').addEventListener('submit', (event) => {
  event.preventDefault();
  const id = el('instance-id').value.trim();
  if (!identifier.test(id)) {
    say('Вкажіть коректний ID екземпляра Engine.', true);
    return;
  }
  void run(async () => {
    if (current?.id !== id) clearInstance();
    render(await readInstance(id));
    say('Стан екземпляра оновлено.');
  });
});

el('event-form').addEventListener('submit', (event) => {
  event.preventDefault();
  if (!current || stale || busy || !token) return;
  const id = current.id;
  const revision = current.revision;
  const trait = el('trait').value;
  const delta = el('delta').value.trim().replace(',', '.');
  if (!Object.hasOwn(current.state.traits, trait) || delta.length > 64 || !decimal.test(delta)) {
    say('Виберіть параметр і введіть десяткове число.', true);
    return;
  }
  if (typeof globalThis.crypto?.randomUUID !== 'function') {
    say('Для створення події потрібен localhost або HTTPS.', true);
    return;
  }
  const eventId = crypto.randomUUID();
  void run(async () => {
    try {
      const updated = await request(instancePath(id) + '/events', {
        method: 'POST', type: 'application/json',
        body: JSON.stringify({ event_id: eventId, expected_revision: revision, trait, delta }),
      });
      if (updated.id !== id || updated.revision <= revision) {
        throw new Error('API не підтвердив нову ревізію.');
      }
      render(updated);
      el('delta').value = '';
      say('Подію застосовано. Ревізія: ' + updated.revision + '.');
    } catch (error) {
      if (error.status === 409) {
        stale = true;
        try {
          render(await readInstance(id));
        } catch (refreshError) {
          if ([401, 403, 404].includes(refreshError.status)) throw refreshError;
          say('Конфлікт і невдале оновлення. Відкрийте екземпляр ще раз. Подію не повторено.', true);
          return;
        }
        say('Конфлікт ревізій. Стан оновлено; перевірте журнал і підтвердьте нову спробу вручну.', true);
        return;
      }
      if (!error.status || error.status >= 500) {
        stale = true;
        say('Результат події не підтверджено. Оновіть екземпляр і перевірте журнал; автоповтору немає.', true);
        return;
      }
      throw error;
    }
  });
});

syncControls();
