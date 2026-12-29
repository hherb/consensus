/**
 * @module model-list
 * Fetches a provider's model list for a model picker and shows, under the
 * picker's free-text input, why a list could not be loaded (issue #187).
 * Without it a wrong base URL, a rejected key and an outage all read
 * "No models found". A picker shows only the answer to its newest fetch
 * (issue #194).
 */

import { api } from './api.js';

const ERROR_CLASS = 'model-list-error';

/** Each picker's newest fetch, keyed by its `custom` input. */
const newestFetch = new WeakMap();

/**
 * Show, or clear, the reason a model list could not be loaded. The note
 * is created after `custom` on first use.
 * @param {HTMLInputElement} custom - the picker's "type a model name" input
 * @param {string} error - the reason; empty clears the note
 */
function showModelListError(custom, error) {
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
 * Clear a picker's note, and drop the answer of a fetch still under way:
 * the picker no longer shows that provider.
 * @param {HTMLInputElement} custom - the picker's "type a model name" input
 */
export function resetModelList(custom) {
    newestFetch.delete(custom);
    showModelListError(custom, '');
}

/**
 * Fetch a provider's models; a failure is shown under `custom`.
 * @param {number|string} providerId
 * @param {HTMLInputElement} custom - the picker's "type a model name" input
 * @returns {Promise<{models: string[], failed: boolean}|null>} the model
 *   ids, empty when the fetch failed; null when the picker has moved on
 *   (a newer fetch or a reset), and the caller must leave it alone
 */
export async function fetchModelList(providerId, custom) {
    const thisFetch = {};
    newestFetch.set(custom, thisFetch);
    let result;
    try {
        result = await api.fetchModels(providerId);
    } catch (e) {
        console.error('Failed to fetch models for provider', providerId, e);
        result = { error: e?.message || String(e) };
    }
    if (newestFetch.get(custom) !== thisFetch) return null;
    showModelListError(custom, result.error || '');
    return { models: result.models || [], failed: Boolean(result.error) };
}

/**
 * The placeholder option of a picker that has no models to list. A failed
 * fetch must not read "No models found" above the note that says why.
 * @param {boolean} failed - whether the fetch failed
 * @returns {string} the option's HTML
 */
export function emptyModelListOption(failed) {
    return `<option value="">${failed ? 'Could not load models' : 'No models found'}</option>`;
}
