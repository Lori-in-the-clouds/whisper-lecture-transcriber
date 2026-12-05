const italianMessages = JSON.parse(document.getElementById('interfaceTranslations').textContent);
const interfaceMessages = new Map();

function t(message, values = {}) {
  if (!message) return '';
  const translation = document.documentElement.lang === 'it' && Object.hasOwn(italianMessages, message)
    ? italianMessages[message] : message;
  return translation.replace(/\{(\w+)\}/g, (placeholder, key) => values[key] ?? placeholder);
}

function localizeTranscriptText(text) {
  if (document.documentElement.lang !== 'it') return text;
  return text.replace(/\[UNTRANSCRIBED AUDIO (\d+\.\d+–\d+\.\d+ s): persistent repetition after all recovery attempts\]/g,
    (_, range) => t('[UNTRANSCRIBED AUDIO {range}: persistent repetition after all recovery attempts]', { range }));
}

function interfaceLocale() {
  return document.documentElement.lang === 'it' ? 'it-IT' : 'en';
}

function interfaceError(message, fallback = 'Something went wrong. Try again.') {
  if (!message) return t(fallback);
  if (message.startsWith('Unsupported format: ')) {
    return t('Unsupported format: {file}', { file: message.slice('Unsupported format: '.length) });
  }
  if (document.documentElement.lang !== 'it' || Object.hasOwn(italianMessages, message)) return t(message);
  return t(fallback);
}

function showInterfaceMessage(element, message, fallback) {
  if (message) interfaceMessages.set(element, { message, fallback });
  else interfaceMessages.delete(element);
  element.textContent = message ? interfaceError(message, fallback) : '';
}

function applyInterfaceLanguage(language) {
  document.documentElement.lang = language;
  for (const element of document.querySelectorAll('[data-i18n]')) element.textContent = t(element.dataset.i18n);
  for (const attribute of ['aria-label', 'title']) {
    for (const element of document.querySelectorAll(`[data-i18n-${attribute}]`)) {
      element.setAttribute(attribute, t(element.getAttribute(`data-i18n-${attribute}`)));
    }
  }
  for (const [element, { message, fallback }] of interfaceMessages) {
    element.textContent = interfaceError(message, fallback);
  }
  window.dispatchEvent(new Event('transcribo:interface-language'));
}
