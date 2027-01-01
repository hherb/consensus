/**
 * @module app
 * Application entrypoint — initialization, event wiring, and bootstrap.
 */

import { $, $$, show, hide, showToast } from './utils.js';
import { state, onStateUpdate, registerSetupCallback } from './state.js';
import { api, initApi } from './api.js';
import { checkAuthStatus, showAuthPhase, showAppPhase, authUser, authRequired, setAuthUser, mailedLink } from './auth.js';
import { renderProviders, openProviderDialog, confirmProvider, editProvider, removeProvider, promptByokKey, confirmByokKey, removeByokKey } from './providers.js';
import { renderProfiles, openEntityDialog, confirmEntity, editProfile, removeProfile, reactivateProfile, renderInactiveProfiles, loadModelsForProvider, selectColorSwatch, loadEntityTools } from './profiles.js';
import { renderPrompts, openPromptDialog, confirmPrompt, editPrompt, removePrompt } from './prompts.js';
import { renderHistory, deleteSelectedDiscussions, loadDiscussion, resolveOutcome } from './history.js';
import { renderSetupTab, renderAvailableEntities, updateStartButton, addToDiscussion, removeFromDiscussion, setModerator, setDevilsAdvocate, onMethodChange, onDefaultContextChange } from './setup.js';
import { onStartDiscussion, onSendMessage, onConfirmModeratorInput, onReassign, doReassign, onMediate, onConclude, onPause, onResume, onReopen, onBack, reopenFromHistory, onCostLimitContinue, onCostLimitConclude, insertEvidenceMarker, processCurrentTurn, onSubmitStructured, onSkipStructured } from './discussion-actions.js';
import { registerStructuredFormHandlers } from './discussion.js';
import { exportAsJson, exportAsHtml, exportAsPdf, toggleExportMenu, closeExportMenu, toggleHistoryExportMenu, closeAllHistoryMenus, exportHistoryDiscussion } from './export.js';
import { openMcpServerDialog, confirmMcpServer, toggleMcpServer, deleteMcpServer, testMcpConnection, initMcpTransportToggle } from './mcp.js';
import { showConsultExpertDialog, onToolProgress } from './experts.js';
import { onUserInputRequest, checkPendingUserInput } from './ask-user.js';
import { loadMemoryConfig, saveMemoryConfig, testMemoryConnection } from './memory.js';
import { renderDocumentPanel, uploadDocument, addDocumentByUrl } from './documents.js';
import { renderImagePanel, uploadImage, addImageByUrl } from './images.js';
import { initMethodSwitchDialog, showSwitchBlockedDialog } from './method-switch.js';

// Register the setup-tab callback so state.js can trigger it without circular imports
registerSetupCallback(renderSetupTab);

// Register the structured-form (#57) submit/skip handlers so discussion.js
// can invoke them without a circular import with discussion-actions.js
// (which already imports renderDiscussion/showTypingIndicator from discussion.js).
registerStructuredFormHandlers(onSubmitStructured, onSkipStructured);

/**
 * Switch to a tab and render its content.
 * @param {string} tabName - Tab identifier
 */
function switchTab(tabName) {
    $$('.tab').forEach(t => t.classList.toggle('active', t.dataset.tab === tabName));
    $$('.tab-content').forEach(tc => tc.classList.add('hidden'));
    const target = $(`#tab-${tabName}`);
    if (target) target.classList.remove('hidden');
    if (tabName === 'settings-providers') renderProviders();
    else if (tabName === 'settings-entities') { renderProfiles(); renderInactiveProfiles(); }
    else if (tabName === 'settings-prompts') renderPrompts();
    else if (tabName === 'history') renderHistory();
    else if (tabName === 'settings-memory') loadMemoryConfig();
    else if (tabName === 'new-discussion') { renderSetupTab(); renderDocumentPanel(); renderImagePanel(); }
}

/**
 * Attach all event listeners for the application UI and load the state.
 * @returns {Promise<void>} Settles once the initial state call has.
 */
function init() {
    // Tab navigation
    $$('.tab').forEach(tab => {
        tab.addEventListener('click', () => switchTab(tab.dataset.tab));
    });

    // Evaluation link — in desktop mode, use bridge to launch eval server
    const evalLink = $('#eval-link');
    // The server does not mount /eval/ in multi-user (auth) mode.
    if (evalLink && authRequired) evalLink.hidden = true;
    if (evalLink && window.pywebview) {
        evalLink.addEventListener('click', async (e) => {
            e.preventDefault();
            evalLink.textContent = 'Opening…';
            try {
                await window.pywebview.api.open_evaluation();
            } catch (err) {
                console.error('Failed to open evaluation:', err);
            }
            evalLink.textContent = 'Evaluation';
        });
    }

    // Provider dialog
    $('#add-provider-btn').addEventListener('click', () => openProviderDialog(null));
    $('#confirm-provider-btn').addEventListener('click', confirmProvider);
    $('#cancel-provider-btn').addEventListener('click', () => hide('#provider-dialog'));

    // BYOK key dialog
    $('#confirm-byok-btn').addEventListener('click', confirmByokKey);
    $('#cancel-byok-btn').addEventListener('click', () => hide('#byok-dialog'));
    $('#byok-remove-btn').addEventListener('click', removeByokKey);

    // Entity profile dialog
    $('#add-profile-btn').addEventListener('click', () => openEntityDialog(null));
    $('#quick-add-btn').addEventListener('click', () => openEntityDialog(null));
    $('#entity-type').addEventListener('change', (e) => {
        if (e.target.value === 'ai') {
            show('#ai-config');
            loadEntityTools($('#entity-edit-id').value || undefined);
        } else {
            hide('#ai-config');
        }
    });
    $('#ai-provider').addEventListener('change', (e) => {
        // With no provider this also clears the last provider's error note.
        loadModelsForProvider(parseInt(e.target.value) || '', '');
    });
    $('#ai-model').addEventListener('change', () => {
        if ($('#ai-model').value) $('#ai-model-custom').value = '';
    });
    $('#color-swatches').addEventListener('click', (e) => {
        const swatch = e.target.closest('.color-swatch');
        if (!swatch) return;
        selectColorSwatch(swatch.dataset.color);
    });
    $('#entity-color-hex').addEventListener('input', (e) => {
        const v = e.target.value;
        if (/^#[0-9a-fA-F]{6}$/.test(v)) selectColorSwatch(v);
    });
    $('#confirm-entity-btn').addEventListener('click', confirmEntity);
    $('#cancel-entity-btn').addEventListener('click', () => hide('#entity-dialog'));

    // Prompt dialog
    $('#add-prompt-btn').addEventListener('click', () => openPromptDialog(null));
    $('#confirm-prompt-btn').addEventListener('click', confirmPrompt);
    $('#cancel-prompt-btn').addEventListener('click', () => hide('#prompt-dialog'));

    // Discussion setup
    $('#entity-search').addEventListener('input', () => renderAvailableEntities());
    $('#topic-input').addEventListener('input', updateStartButton);
    $('#discussion-method').addEventListener('change', onMethodChange);
    $('#default-context-strategy').addEventListener('change', onDefaultContextChange);
    $('#default-context-window').addEventListener('change', onDefaultContextChange);
    $('#start-btn').addEventListener('click', onStartDiscussion);

    // Discussion phase
    $('#send-btn').addEventListener('click', onSendMessage);
    $('#message-input').addEventListener('keydown', (e) => {
        if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); onSendMessage(); }
    });
    $('#reassign-btn').addEventListener('click', onReassign);
    $('#mediate-btn').addEventListener('click', onMediate);
    $('#pause-btn').addEventListener('click', onPause);
    $('#resume-btn').addEventListener('click', onResume);
    $('#reopen-btn').addEventListener('click', onReopen);
    $('#conclude-btn').addEventListener('click', onConclude);
    $('#cost-limit-continue-btn').addEventListener('click', onCostLimitContinue);
    $('#cost-limit-conclude-btn').addEventListener('click', onCostLimitConclude);
    initMethodSwitchDialog({ onConclude, processCurrentTurn });
    $('#export-btn').addEventListener('click', () => toggleExportMenu());
    document.addEventListener('click', (ev) => {
        if (!ev.target.closest('.export-dropdown')) {
            closeExportMenu();
            closeAllHistoryMenus();
        }
    });
    $('#back-btn').addEventListener('click', onBack);

    // Moderator dialog
    $('#confirm-moderator-btn').addEventListener('click', onConfirmModeratorInput);
    $('#cancel-moderator-btn').addEventListener('click', () => hide('#moderator-dialog'));
    $('#moderator-input').addEventListener('keydown', (e) => {
        if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); onConfirmModeratorInput(); }
    });

    // Reassign dialog
    $('#cancel-reassign-btn').addEventListener('click', () => hide('#reassign-dialog'));

    // Close dialogs on overlay click
    $$('.dialog-overlay').forEach(overlay => {
        overlay.addEventListener('click', (e) => { if (e.target === overlay) hide(overlay); });
    });

    // Enter key in dialogs
    $('#entity-name').addEventListener('keydown', (e) => { if (e.key === 'Enter') confirmEntity(); });
    $('#prov-name').addEventListener('keydown', (e) => { if (e.key === 'Enter') confirmProvider(); });

    // Event delegation for dynamically rendered buttons
    document.addEventListener('click', (e) => {
        const target = e.target.closest('[data-action]');
        if (!target) return;
        const action = target.dataset.action;
        const id = target.dataset.id != null ? Number(target.dataset.id) : null;
        switch (action) {
            case 'edit-provider': editProvider(id); break;
            case 'delete-provider': removeProvider(id); break;
            case 'set-byok': promptByokKey(id); break;
            case 'edit-profile': editProfile(id); break;
            case 'delete-profile': removeProfile(id); break;
            case 'reactivate-profile': reactivateProfile(id); break;
            case 'edit-prompt': editPrompt(id); break;
            case 'delete-prompt': removePrompt(id); break;
            case 'load-discussion': loadDiscussion(id); break;
            case 'reopen-discussion': reopenFromHistory(id); break;
            case 'resolve-yes': resolveOutcome(id, 'yes'); break;
            case 'resolve-no': resolveOutcome(id, 'no'); break;
            case 'delete-selected': deleteSelectedDiscussions(); break;
            case 'add-to-discussion': addToDiscussion(id); break;
            case 'set-moderator': setModerator(id); break;
            case 'set-devils-advocate': setDevilsAdvocate(id); break;
            case 'remove-from-discussion': removeFromDiscussion(id); break;
            case 'do-reassign': doReassign(id); break;
            case 'export-json': closeExportMenu(); exportAsJson(); break;
            case 'export-html': closeExportMenu(); exportAsHtml(); break;
            case 'export-pdf': closeExportMenu(); exportAsPdf(); break;
            case 'toggle-history-export': toggleHistoryExportMenu(id); break;
            case 'export-history-json': closeAllHistoryMenus(); exportHistoryDiscussion(id, 'json'); break;
            case 'export-history-html': closeAllHistoryMenus(); exportHistoryDiscussion(id, 'html'); break;
            case 'export-history-pdf': closeAllHistoryMenus(); exportHistoryDiscussion(id, 'pdf'); break;
            case 'test-mcp': testMcpConnection(id); break;
            case 'toggle-mcp': toggleMcpServer(id); break;
            case 'edit-mcp': { const srv = (state.mcp_servers || []).find(s => s.id === id); if (srv) openMcpServerDialog(srv); break; }
            case 'delete-mcp': deleteMcpServer(id); break;
            case 'consult-expert-btn': showConsultExpertDialog(); break;
            case 'attach-evidence-btn': insertEvidenceMarker(); break;
        }
    });

    // MCP Server dialog
    const addMcpBtn = $('#add-mcp-server-btn');
    if (addMcpBtn) addMcpBtn.addEventListener('click', () => openMcpServerDialog(null));
    const confirmMcpBtn = $('#confirm-mcp-btn');
    if (confirmMcpBtn) confirmMcpBtn.addEventListener('click', confirmMcpServer);
    const cancelMcpBtn = $('#cancel-mcp-btn');
    if (cancelMcpBtn) cancelMcpBtn.addEventListener('click', () => hide('#mcp-server-dialog'));
    initMcpTransportToggle();

    // Memory config
    const memorySaveBtn = $('#memory-save-btn');
    if (memorySaveBtn) memorySaveBtn.addEventListener('click', saveMemoryConfig);
    const memoryTestBtn = $('#memory-test-btn');
    if (memoryTestBtn) memoryTestBtn.addEventListener('click', testMemoryConnection);

    // Document management
    const docUploadBtn = $('#doc-upload-btn');
    if (docUploadBtn) docUploadBtn.addEventListener('click', uploadDocument);
    const docUrlAddBtn = $('#doc-url-add-btn');
    if (docUrlAddBtn) docUrlAddBtn.addEventListener('click', addDocumentByUrl);
    const docUrlInput = $('#doc-url-input');
    if (docUrlInput) docUrlInput.addEventListener('keydown', (e) => {
        if (e.key === 'Enter') addDocumentByUrl();
    });

    // Image management
    const imgUploadBtn = $('#img-upload-btn');
    if (imgUploadBtn) imgUploadBtn.addEventListener('click', uploadImage);
    const imgUrlAddBtn = $('#img-url-add-btn');
    if (imgUrlAddBtn) imgUrlAddBtn.addEventListener('click', addImageByUrl);
    const imgUrlInput = $('#img-url-input');
    if (imgUrlInput) imgUrlInput.addEventListener('keydown', (e) => {
        if (e.key === 'Enter') addImageByUrl();
    });

    // Load initial state
    return api.getState().then(s => {
        onStateUpdate(s);
        renderSetupTab();
        // Re-show ask_user input bubble if there's a pending request
        if (s && s.pending_user_input) checkPendingUserInput(s.pending_user_input);
        // Re-show the blocked-switch recovery dialog after a reload
        if (s && s.pending_method_switch) showSwitchBlockedDialog(s.pending_method_switch);
    });
}

/**
 * Surface silent frontend failures as toasts.
 * An uncaught exception or unhandled promise rejection in the turn cycle
 * otherwise looks exactly like a hang — the 2026-07-20 "Kimi hanging"
 * incident was invisible for this reason.
 */
function installGlobalErrorHandlers() {
    // bootstrap() can run twice (pywebviewready + detection fallback);
    // never register the listeners twice.
    if (window.__globalErrorHandlersInstalled) return;
    window.__globalErrorHandlersInstalled = true;
    window.addEventListener('error', (e) => {
        showToast(`Unexpected error: ${e.message}`, 8000, 'warning');
    });
    window.addEventListener('unhandledrejection', (e) => {
        const msg = e.reason?.message || String(e.reason);
        showToast(`Unexpected error: ${msg}`, 8000, 'warning');
    });
}

/**
 * Bootstrap the application — detect mode, check auth, initialize.
 */
async function bootstrap() {
    installGlobalErrorHandlers();
    initApi({
        showAuthPhase,
        getAuthRequired: () => authRequired,
        setAuthUser: (u) => setAuthUser(u),
    });

    // In web mode, check auth status before initializing the app
    if (!window.pywebview) {
        await checkAuthStatus();
        if (authRequired && (!authUser || mailedLink())) {
            showAuthPhase();
            return;
        }
    }

    const firstState = init();

    if (window.pywebview) {
        // Expose callbacks for pywebview Python→JS evaluate_js() calls
        window.onStateUpdate = onStateUpdate;
        window.onToolProgress = onToolProgress;
        window.onUserInputRequest = onUserInputRequest;
    } else {
        // SSE connection for real-time events (web mode only). Opened once
        // the first state call has settled: in --multi-user a first visit
        // has no session cookie yet, and a stream opened alongside that call
        // would be bound to a session of its own, never seeing this
        // session's tool progress or ask_user requests.
        // Failed reopens in a row; reset once a stream opens.
        let reopenAttempts = 0;
        const reopenEventStream = () => {
            if (reopenAttempts >= SSE_REOPEN_MAX_ATTEMPTS) {
                showToast('Live updates disconnected: tool progress and '
                    + 'questions from AI participants will not appear. '
                    + 'Reload the page to reconnect.',
                    SSE_GIVE_UP_TOAST_MS, 'warning');
                return;
            }
            // Backoff also caps how many sessions a tab that keeps losing
            // its cookie can create: each get_state here makes one.
            const delay = SSE_REOPEN_DELAY_MS * 2 ** reopenAttempts++;
            setTimeout(() => {
                api.getState().then((r) => {
                    if (r && r.error) throw new Error(r.error);
                    openEventStream();
                }).catch((e) => {
                    console.warn('SSE reopen failed:', e);
                    reopenEventStream();
                });
            }, delay);
        };
        const openEventStream = () => {
            const evtSource = new EventSource('/api/events');
            evtSource.onopen = () => { reopenAttempts = 0; };
            evtSource.addEventListener('tool_progress', (e) => {
                onToolProgress(JSON.parse(e.data));
            });
            evtSource.addEventListener('user_input_request', (e) => {
                onUserInputRequest(JSON.parse(e.data));
            });
            evtSource.addEventListener('session_expired', () => {
                showToast('Your session expired after inactivity; '
                    + 'a new, empty one has been started.',
                    SSE_GIVE_UP_TOAST_MS, 'warning');
            });
            evtSource.onerror = () => {
                if (evtSource.readyState !== EventSource.CLOSED) {
                    console.debug('SSE reconnecting...');
                    return;
                }
                // An error status closes EventSource for good: in
                // --multi-user the session expired (#135), and only a
                // dispatch call creates the next one. Make one, then rebind.
                console.debug('SSE closed; reopening after get_state');
                reopenEventStream();
            };
        };
        // finally, not then(f, f): a failed first load must still reach
        // the global unhandledrejection toast.
        firstState.finally(openEventStream);
    }

    // Show user bar if authenticated
    if (authUser) {
        showAppPhase();
    }
}

// Bootstrap: detect pywebview or fall back to web mode
const WEBVIEW_DETECT_TIMEOUT_MS = 100;
// Wait before reopening an SSE stream the server closed (expired session);
// doubled per failed attempt, up to SSE_REOPEN_MAX_ATTEMPTS (~1 min total).
const SSE_REOPEN_DELAY_MS = 2000;
const SSE_REOPEN_MAX_ATTEMPTS = 5;
// How long the session-expired and gave-up notices stay up.
const SSE_GIVE_UP_TOAST_MS = 15000;
if (window.pywebview) { bootstrap(); }
else {
    window.addEventListener('pywebviewready', bootstrap);
    setTimeout(() => { if (!api) bootstrap(); }, WEBVIEW_DETECT_TIMEOUT_MS);
}
