/**
 * @module model-list
 * Fetches a provider's model list for a model picker and shows, under the
 * picker's free-text input, why a list could not be loaded (issue #187).
 * Without it a wrong base URL, a rejected key and an outage all read
 * "No models found".
 */

import { api } from './api.js';

const ERROR_CLASS = 'model-list-error';

/**
 * Show, or clear, the reason a model list could not be loaded. The note
 * is created after `custom` on first use.
 * @param {HTMLInputElement} custom - the picker's "type a model name" input
 * @param {string} error - the reason; empty clears the note
 */
export function showModelListError(custom, error) {
    let note = custom.nextElementSibling;
    if (!note?.classList.contains(ERROR_CLASS)) {
        note = document.createElement('p');
        note.className = ERROR_CLASS;
        note.setAttribute('role', 'status');
        custom.insertAdjacentElement('afterend', note);
    }
    note.textContent = error
        ? `Could not load this provider's model list. You can still type a model name. Reason: ${error}`
        : '';
}

/**
 * Fetch a provider's models; a failure is shown under `custom`.
 * @param {number|string} providerId
 * @param {HTMLInputElement} custom - the picker's "type a model name" input
 * @returns {Promise<string[]>} the model ids; empty when the fetch failed
 */
export async function fetchModelList(providerId, custom) {
    let result;
    try {
        result = await api.fetchModels(providerId);
    } catch (e) {
        console.error('Failed to fetch models for provider', providerId, e);
        result = { error: e?.message || String(e) };
    }
    showModelListError(custom, result.error || '');
    return result.models || [];
}
