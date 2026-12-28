mod backend;
mod window;

use backend::{
    cancel_action as backend_cancel_action, close_session,
    create_session,
    decide_action as backend_decide_action,
    get_action_audit as backend_action_audit,
    get_extension_body as backend_extension_body,
    get_extension_definition as backend_extension_definition,
    get_extension_detail as backend_extension_detail,
    get_extension_errors as backend_extension_errors,
    get_extension_runtime as backend_extension_runtime,
    get_extension_runs as backend_extension_runs,
    get_extensions as backend_extensions,
    get_action_capabilities as backend_action_capabilities,
    get_action_status as backend_action_status,
    get_pending_actions as backend_pending_actions,
    invoke_extension as backend_invoke_extension,
    answer_extension_input as backend_answer_extension_input,
    write_extension_credential as backend_write_extension_credential,
    get_extension_oauth as backend_get_extension_oauth,
    start_extension_oauth as backend_start_extension_oauth,
    complete_extension_oauth as backend_complete_extension_oauth,
    forget_extension_oauth as backend_forget_extension_oauth,
    disconnect_extension as backend_disconnect_extension,
    list_agents as backend_list_agents,
    invoke_agent as backend_invoke_agent,
    list_agent_runs as backend_list_agent_runs,
    list_agent_tools as backend_list_agent_tools,
    cancel_agent as backend_cancel_agent,
    create_agent as backend_create_agent,
    update_agent as backend_update_agent,
    delete_agent as backend_delete_agent,
    propose_action as backend_propose_action,
    set_extension_state as backend_set_extension_state,
    get_desktop_status as backend_desktop_status, get_json,
    delete_local_model as backend_delete_local_model,
    search_model_hub as backend_search_model_hub,
    get_hub_repository as backend_get_hub_repository,
    get_model_drafters as backend_get_model_drafters,
    start_drafter_download as backend_start_drafter_download,
    get_hub_token as backend_get_hub_token,
    save_hub_token as backend_save_hub_token,
    delete_hub_token as backend_delete_hub_token,
    get_model_download as backend_get_model_download,
    start_model_download as backend_start_model_download,
    cancel_model_download as backend_cancel_model_download,
    choose_local_model as backend_choose_local_model,
    get_local_models as backend_local_models,
    save_local_model_settings as backend_save_local_model_settings,
    get_operator_config as backend_operator_config,
    get_resident_voice_status as backend_resident_voice_status,
    get_session_status as backend_session_status, get_session_turns as backend_session_turns,
    get_wake_status as backend_wake_status,
    invoke_resident_ptt as backend_invoke_resident_ptt, rotate_secret_store_key as backend_rotate_secret_store_key,
    set_resident_voice_mode as backend_set_resident_voice_mode,
    set_resident_voice_tts_voice as backend_set_resident_voice_tts_voice,
    start_resident_voice_stream as backend_start_resident_voice_stream,
    start_wake_monitor as backend_start_wake_monitor,
    stop_resident_voice_stream as backend_stop_resident_voice_stream,
    stop_wake_monitor as backend_stop_wake_monitor,
    submit_text_turn,
    toggle_wake_monitor as backend_toggle_wake_monitor,
    wait_healthy,
    write_operator_config as backend_write_operator_config, BackendProcessManager,
};
use reqwest::blocking::Client;
use serde_json::{json, Value};
use std::sync::{Arc, Mutex};
use std::time::Duration;
use tauri::{
    menu::{Menu, MenuItem},
    tray::TrayIconBuilder,
    Manager, State,
};
use tauri_plugin_opener::OpenerExt;

struct DesktopState {
    backend: Arc<Mutex<BackendProcessManager>>,
    http_client: Client,
    session_id: Arc<Mutex<Option<String>>>,
}

fn backend_base_url(state: &DesktopState) -> Result<String, String> {
    let manager = state
        .backend
        .lock()
        .map_err(|_| "backend manager lock poisoned".to_string())?;
    Ok(manager.base_url())
}

fn adopt_session(state: &DesktopState, session_id: &str) -> Result<(), String> {
    *state.session_id.lock().map_err(|_| "session lock poisoned".to_string())? = Some(session_id.to_string());
    Ok(())
}

/// Follows the backend to the conversation named in a session status response.
fn adopt_session_from(state: &State<'_, DesktopState>, status_body: &str) -> Result<(), String> {
    match backend::active_session(status_body) {
        Some(session) => adopt_session(state, &session.session_id),
        None => Ok(()),
    }
}

fn required_conversation_id(session_id: String) -> Result<String, String> {
    let valid = !session_id.is_empty()
        && session_id.chars().all(|c| c.is_ascii_alphanumeric() || c == '-' || c == '_');
    if valid { Ok(session_id) } else { Err("conversation id is invalid".to_string()) }
}

#[tauri::command]
fn list_conversations(state: State<'_, DesktopState>) -> Result<String, String> {
    let base_url = backend_base_url(&state)?;
    backend::list_conversations(&state.http_client, &base_url)
}

#[tauri::command]
fn new_conversation(state: State<'_, DesktopState>) -> Result<String, String> {
    let base_url = backend_base_url(&state)?;
    let session = create_session(&state.http_client, &base_url)?;
    adopt_session(&state, &session.session_id)?;
    Ok(json!({ "session_id": session.session_id }).to_string())
}

#[tauri::command]
fn open_conversation(session_id: String, state: State<'_, DesktopState>) -> Result<String, String> {
    let base_url = backend_base_url(&state)?;
    let body = backend::open_conversation(&state.http_client, &base_url, &required_conversation_id(session_id)?)?;
    adopt_session_from(&state, &body)?;
    Ok(body)
}

#[tauri::command]
fn delete_conversation(session_id: String, state: State<'_, DesktopState>) -> Result<String, String> {
    let base_url = backend_base_url(&state)?;
    let body = backend::delete_conversation(&state.http_client, &base_url, &required_conversation_id(session_id)?)?;
    adopt_session_from(&state, &body)?;
    Ok(body)
}

fn start_backend_inner(state: &DesktopState) -> Result<String, String> {
    let (base_url, diagnostics) = {
        let mut manager = state
            .backend
            .lock()
            .map_err(|_| "backend manager lock poisoned".to_string())?;
        let diagnostics = match manager.spawn_backend() {
            Ok(diagnostics) => diagnostics,
            Err(err) => return Err(manager.startup_failure_payload(&err)),
        };
        (manager.base_url(), diagnostics)
    };

    if let Err(err) = wait_healthy(
        &state.http_client,
        &base_url,
        Duration::from_secs(90),
        || {
            let mut manager = state
                .backend
                .lock()
                .map_err(|_| "backend manager lock poisoned".to_string())?;
            manager.exited_status()
        },
    ) {
        let manager = state
            .backend
            .lock()
            .map_err(|_| "backend manager lock poisoned".to_string())?;
        return Err(manager.startup_failure_payload(&err));
    }

    let session = match backend::get_session_status(&state.http_client, &base_url)
        .ok()
        .and_then(|body| backend::active_session(&body))
    {
        Some(session) => session,
        None => create_session(&state.http_client, &base_url)?,
    };
    adopt_session(state, &session.session_id)?;

    serde_json::to_string(&json!({
        "status": "ok",
        "session_id": session.session_id,
        "state": session.state,
        "turn_count": session.turn_count,
        "diagnostics": diagnostics
    }))
    .map_err(|err| format!("failed to serialize start_backend response: {err}"))
}

#[tauri::command]
async fn start_backend(state: State<'_, DesktopState>) -> Result<String, String> {
    let state_clone = DesktopState {
        backend: Arc::clone(&state.backend),
        http_client: state.http_client.clone(),
        session_id: Arc::clone(&state.session_id),
    };
    tauri::async_runtime::spawn_blocking(move || start_backend_inner(&state_clone))
        .await
        .map_err(|error| error.to_string())?
}

fn stop_backend_inner(state: &DesktopState) -> Result<(), String> {
    let base_url = backend_base_url(state)?;
    let session = {
        let active_session = state
            .session_id
            .lock()
            .map_err(|_| "session lock poisoned".to_string())?;
        active_session.clone()
    };
    run_shutdown_sequence(
        || {
            if let Some(session_id) = session {
                close_session(&state.http_client, &base_url, &session_id)
            } else {
                Ok(())
            }
        },
        || {
            let mut manager = state
                .backend
                .lock()
                .map_err(|_| "backend manager lock poisoned".to_string())?;
            manager.shutdown_or_kill(&state.http_client)
        },
    )?;
    *state.session_id.lock().map_err(|_| "session lock poisoned".to_string())? = None;
    Ok(())
}

#[tauri::command]
async fn stop_backend(state: State<'_, DesktopState>) -> Result<(), String> {
    let state_clone = DesktopState {
        backend: Arc::clone(&state.backend),
        http_client: state.http_client.clone(),
        session_id: Arc::clone(&state.session_id),
    };
    tauri::async_runtime::spawn_blocking(move || stop_backend_inner(&state_clone))
        .await
        .map_err(|error| error.to_string())?
}

fn run_shutdown_sequence<C, K>(close: C, kill: K) -> Result<(), String>
where
    C: FnOnce() -> Result<(), String>,
    K: FnOnce() -> Result<(), String>,
{
    close()?;
    kill()
}

#[tauri::command]
fn get_readiness(state: State<'_, DesktopState>) -> Result<String, String> {
    let base_url = backend_base_url(&state)?;
    get_json(&state.http_client, &base_url, "/readiness")
}

#[tauri::command]
fn get_session_status(state: State<'_, DesktopState>) -> Result<String, String> {
    let base_url = backend_base_url(&state)?;
    backend_session_status(&state.http_client, &base_url)
}

#[tauri::command]
fn get_session_turns(after: Option<String>, state: State<'_, DesktopState>) -> Result<String, String> {
    let base_url = backend_base_url(&state)?;
    backend_session_turns(&state.http_client, &base_url, after.as_deref())
}

#[tauri::command]
fn get_desktop_status(state: State<'_, DesktopState>) -> Result<String, String> {
    let base_url = backend_base_url(&state)?;
    backend_desktop_status(&state.http_client, &base_url)
}

#[tauri::command]
async fn invoke_resident_ptt(state: State<'_, DesktopState>) -> Result<String, String> {
    let base_url = backend_base_url(&state)?;
    let client = state.http_client.clone();
    tauri::async_runtime::spawn_blocking(move || backend_invoke_resident_ptt(&client, &base_url))
        .await
        .map_err(|error| error.to_string())?
}

#[tauri::command]
fn get_wake_status(state: State<'_, DesktopState>) -> Result<String, String> {
    let base_url = backend_base_url(&state)?;
    backend_wake_status(&state.http_client, &base_url)
}

#[tauri::command]
fn get_resident_voice_status(state: State<'_, DesktopState>) -> Result<String, String> {
    let base_url = backend_base_url(&state)?;
    backend_resident_voice_status(&state.http_client, &base_url)
}

#[tauri::command]
fn start_resident_voice_stream(state: State<'_, DesktopState>) -> Result<String, String> {
    let base_url = backend_base_url(&state)?;
    backend_start_resident_voice_stream(&state.http_client, &base_url)
}

#[tauri::command]
fn stop_resident_voice_stream(state: State<'_, DesktopState>) -> Result<String, String> {
    let base_url = backend_base_url(&state)?;
    backend_stop_resident_voice_stream(&state.http_client, &base_url)
}

#[tauri::command]
fn set_resident_voice_mode(mode: String, state: State<'_, DesktopState>) -> Result<String, String> {
    let trimmed = mode.trim();
    if trimmed.is_empty() {
        return Err("resident voice mode is empty".to_string());
    }
    let base_url = backend_base_url(&state)?;
    backend_set_resident_voice_mode(&state.http_client, &base_url, trimmed)
}

#[tauri::command]
fn set_resident_voice_tts_voice(
    voice: String,
    state: State<'_, DesktopState>,
) -> Result<String, String> {
    let trimmed = voice.trim();
    if trimmed.is_empty() {
        return Err("resident voice tts voice is empty".to_string());
    }
    let base_url = backend_base_url(&state)?;
    backend_set_resident_voice_tts_voice(&state.http_client, &base_url, trimmed)
}

#[tauri::command]
fn start_wake_monitor(state: State<'_, DesktopState>) -> Result<String, String> {
    let base_url = backend_base_url(&state)?;
    backend_start_wake_monitor(&state.http_client, &base_url)
}

#[tauri::command]
fn stop_wake_monitor(state: State<'_, DesktopState>) -> Result<String, String> {
    let base_url = backend_base_url(&state)?;
    backend_stop_wake_monitor(&state.http_client, &base_url)
}

#[tauri::command]
fn toggle_wake_monitor(state: State<'_, DesktopState>) -> Result<String, String> {
    let base_url = backend_base_url(&state)?;
    backend_toggle_wake_monitor(&state.http_client, &base_url)
}

#[tauri::command]
fn get_operator_config(state: State<'_, DesktopState>) -> Result<String, String> {
    let base_url = backend_base_url(&state)?;
    backend_operator_config(&state.http_client, &base_url)
}

#[tauri::command]
fn write_operator_config(fields: Value, state: State<'_, DesktopState>) -> Result<String, String> {
    let base_url = backend_base_url(&state)?;
    backend_write_operator_config(&state.http_client, &base_url, fields)
}

#[tauri::command]
fn get_local_models(state: State<'_, DesktopState>) -> Result<String, String> {
    let base_url = backend_base_url(&state)?;
    backend_local_models(&state.http_client, &base_url)
}

#[tauri::command]
fn choose_local_model(model_id: String, state: State<'_, DesktopState>) -> Result<String, String> {
    let base_url = backend_base_url(&state)?;
    backend_choose_local_model(&state.http_client, &base_url, &model_id)
}

#[tauri::command]
fn save_local_model_settings(
    model_id: String,
    settings: Value,
    state: State<'_, DesktopState>,
) -> Result<String, String> {
    let base_url = backend_base_url(&state)?;
    backend_save_local_model_settings(&state.http_client, &base_url, &model_id, settings)
}

#[tauri::command]
fn get_profile(state: State<'_, DesktopState>) -> Result<String, String> {
    let base_url = backend_base_url(&state)?;
    backend::get_profile(&state.http_client, &base_url)
}

#[tauri::command]
fn save_profile_memory(memory: String, previous: String, state: State<'_, DesktopState>) -> Result<String, String> {
    let base_url = backend_base_url(&state)?;
    backend::save_profile_memory(&state.http_client, &base_url, &memory, &previous)
}

// The backend names the file, so the window cannot open a path of its own choosing.
#[tauri::command]
async fn open_model_folder(
    model_id: String,
    app: tauri::AppHandle,
    state: State<'_, DesktopState>,
) -> Result<(), String> {
    let base_url = backend_base_url(&state)?;
    let client = state.http_client.clone();
    tauri::async_runtime::spawn_blocking(move || {
        let path = local_model_path(&backend_local_models(&client, &base_url)?, &model_id)?;
        #[cfg(windows)]
        let opened = app.opener().reveal_item_in_dir(path);
        // Selecting the file would follow the Hugging Face cache's link to its unnamed blob.
        #[cfg(not(windows))]
        let opened = app
            .opener()
            .open_path(path.parent().unwrap_or(&path).to_string_lossy(), None::<&str>);
        opened.map_err(|error| error.to_string())
    })
    .await
    .map_err(|error| error.to_string())?
}

fn local_model_path(models: &str, model_id: &str) -> Result<std::path::PathBuf, String> {
    let models: Value = serde_json::from_str(models).map_err(|error| error.to_string())?;
    models["models"]
        .as_array()
        .into_iter()
        .flatten()
        .find(|model| model["model_id"] == model_id)
        .and_then(|model| model["path"].as_str())
        .map(Into::into)
        .ok_or_else(|| "this model is not on this computer".to_string())
}

// Commands that wait on Hugging Face or the disk leave the shared pool free.
#[tauri::command]
async fn delete_local_model(
    model_id: String,
    state: State<'_, DesktopState>,
) -> Result<String, String> {
    let base_url = backend_base_url(&state)?;
    let client = state.http_client.clone();
    tauri::async_runtime::spawn_blocking(move || {
        backend_delete_local_model(&client, &base_url, &model_id)
    })
    .await
    .map_err(|error| error.to_string())?
}

#[tauri::command]
async fn get_model_drafters(
    model_id: String,
    state: State<'_, DesktopState>,
) -> Result<String, String> {
    let base_url = backend_base_url(&state)?;
    let client = state.http_client.clone();
    tauri::async_runtime::spawn_blocking(move || {
        backend_get_model_drafters(&client, &base_url, &model_id)
    })
    .await
    .map_err(|error| error.to_string())?
}

#[tauri::command]
async fn start_drafter_download(
    drafter_id: String,
    state: State<'_, DesktopState>,
) -> Result<String, String> {
    let base_url = backend_base_url(&state)?;
    let client = state.http_client.clone();
    tauri::async_runtime::spawn_blocking(move || {
        backend_start_drafter_download(&client, &base_url, &drafter_id)
    })
    .await
    .map_err(|error| error.to_string())?
}

#[tauri::command]
async fn search_model_hub(
    query: String,
    order: String,
    state: State<'_, DesktopState>,
) -> Result<String, String> {
    let base_url = backend_base_url(&state)?;
    let client = state.http_client.clone();
    tauri::async_runtime::spawn_blocking(move || {
        backend_search_model_hub(&client, &base_url, &query, &order)
    })
    .await
    .map_err(|error| error.to_string())?
}

#[tauri::command]
async fn get_hub_repository(
    repository: String,
    state: State<'_, DesktopState>,
) -> Result<String, String> {
    let base_url = backend_base_url(&state)?;
    let client = state.http_client.clone();
    tauri::async_runtime::spawn_blocking(move || {
        backend_get_hub_repository(&client, &base_url, &repository)
    })
    .await
    .map_err(|error| error.to_string())?
}

#[tauri::command]
fn get_hub_token(state: State<'_, DesktopState>) -> Result<String, String> {
    let base_url = backend_base_url(&state)?;
    backend_get_hub_token(&state.http_client, &base_url)
}

#[tauri::command]
async fn save_hub_token(
    token: String,
    state: State<'_, DesktopState>,
) -> Result<String, String> {
    let base_url = backend_base_url(&state)?;
    let client = state.http_client.clone();
    tauri::async_runtime::spawn_blocking(move || {
        backend_save_hub_token(&client, &base_url, &token)
    })
    .await
    .map_err(|error| error.to_string())?
}

#[tauri::command]
fn delete_hub_token(state: State<'_, DesktopState>) -> Result<String, String> {
    let base_url = backend_base_url(&state)?;
    backend_delete_hub_token(&state.http_client, &base_url)
}

#[tauri::command]
fn get_model_download(state: State<'_, DesktopState>) -> Result<String, String> {
    let base_url = backend_base_url(&state)?;
    backend_get_model_download(&state.http_client, &base_url)
}

#[tauri::command]
async fn start_model_download(
    repository: String,
    quantization: String,
    state: State<'_, DesktopState>,
) -> Result<String, String> {
    let base_url = backend_base_url(&state)?;
    let client = state.http_client.clone();
    tauri::async_runtime::spawn_blocking(move || {
        backend_start_model_download(&client, &base_url, &repository, &quantization)
    })
    .await
    .map_err(|error| error.to_string())?
}

#[tauri::command]
fn cancel_model_download(state: State<'_, DesktopState>) -> Result<String, String> {
    let base_url = backend_base_url(&state)?;
    backend_cancel_model_download(&state.http_client, &base_url)
}

#[tauri::command]
fn rotate_secret_store_key(state: State<'_, DesktopState>) -> Result<String, String> {
    let base_url = backend_base_url(&state)?;
    backend_rotate_secret_store_key(&state.http_client, &base_url)
}

fn required_extension_id(extension_id: String) -> Result<String, String> {
    let trimmed = extension_id.trim();
    if trimmed.is_empty() {
        return Err("extension_id is empty".to_string());
    }
    Ok(trimmed.to_string())
}

fn required_extension_state(state: String) -> Result<String, String> {
    match state.trim() {
        "enabled" => Ok("enabled".to_string()),
        "disabled" => Ok("disabled".to_string()),
        "retired" => Ok("retired".to_string()),
        _ => Err("extension state must be enabled, disabled, or retired".to_string()),
    }
}

fn required_proposal_id(proposal_id: String) -> Result<String, String> {
    let trimmed = proposal_id.trim();
    if trimmed.is_empty() {
        return Err("action proposal_id is empty".to_string());
    }
    Ok(trimmed.to_string())
}

fn required_action_outcome(outcome: String) -> Result<String, String> {
    match outcome.trim() {
        "approved" => Ok("approved".to_string()),
        "denied" => Ok("denied".to_string()),
        _ => Err("action outcome must be approved or denied".to_string()),
    }
}

fn required_action_reason(reason: String) -> Result<String, String> {
    let trimmed = reason.trim();
    if trimmed.is_empty() {
        return Err("action reason is empty".to_string());
    }
    Ok(trimmed.to_string())
}

fn optional_trimmed(value: Option<String>) -> Option<String> {
    value.and_then(|item| {
        let trimmed = item.trim();
        (!trimmed.is_empty()).then(|| trimmed.to_string())
    })
}

#[tauri::command]
fn get_action_capabilities(state: State<'_, DesktopState>) -> Result<String, String> {
    let base_url = backend_base_url(&state)?;
    backend_action_capabilities(&state.http_client, &base_url)
}

#[tauri::command]
fn get_pending_actions(state: State<'_, DesktopState>) -> Result<String, String> {
    let base_url = backend_base_url(&state)?;
    backend_pending_actions(&state.http_client, &base_url)
}

#[tauri::command]
fn get_action_audit(limit: Option<u32>, state: State<'_, DesktopState>) -> Result<String, String> {
    let base_url = backend_base_url(&state)?;
    backend_action_audit(&state.http_client, &base_url, limit.unwrap_or(20))
}

#[tauri::command]
async fn propose_action(
    capability_id: String,
    arguments: Option<Value>,
    reason: String,
    proposed_by: Option<String>,
    state: State<'_, DesktopState>,
) -> Result<String, String> {
    let base_url = backend_base_url(&state)?;
    let capability_id = required_proposal_id(capability_id)?;
    let reason = required_action_reason(reason)?;
    let proposed_by = optional_trimmed(proposed_by).unwrap_or_else(|| "operator".to_string());
    let arguments = arguments.unwrap_or_else(|| json!({}));
    let client = state.http_client.clone();
    tauri::async_runtime::spawn_blocking(move || {
        backend_propose_action(
            &client,
            &base_url,
            &capability_id,
            arguments,
            &reason,
            &proposed_by,
        )
    })
    .await
    .map_err(|error| error.to_string())?
}

#[tauri::command]
fn get_action_status(
    proposal_id: String,
    state: State<'_, DesktopState>,
) -> Result<String, String> {
    let base_url = backend_base_url(&state)?;
    backend_action_status(
        &state.http_client,
        &base_url,
        &required_proposal_id(proposal_id)?,
    )
}

#[tauri::command]
async fn decide_action(
    proposal_id: String,
    outcome: String,
    reason: Option<String>,
    state: State<'_, DesktopState>,
) -> Result<String, String> {
    let base_url = backend_base_url(&state)?;
    let proposal_id = required_proposal_id(proposal_id)?;
    let outcome = required_action_outcome(outcome)?;
    let reason = optional_trimmed(reason);
    let client = state.http_client.clone();
    tauri::async_runtime::spawn_blocking(move || {
        backend_decide_action(&client, &base_url, &proposal_id, &outcome, reason.as_deref())
    }).await.map_err(|error| error.to_string())?
}

#[tauri::command]
fn get_extensions(state: State<'_, DesktopState>) -> Result<String, String> {
    let base_url = backend_base_url(&state)?;
    backend_extensions(&state.http_client, &base_url)
}

#[tauri::command]
fn get_extension_errors(state: State<'_, DesktopState>) -> Result<String, String> {
    let base_url = backend_base_url(&state)?;
    backend_extension_errors(&state.http_client, &base_url)
}

#[tauri::command]
fn get_extension_detail(
    extension_id: String,
    state: State<'_, DesktopState>,
) -> Result<String, String> {
    let base_url = backend_base_url(&state)?;
    backend_extension_detail(
        &state.http_client,
        &base_url,
        &required_extension_id(extension_id)?,
    )
}

#[tauri::command]
fn get_extension_body(
    extension_id: String,
    state: State<'_, DesktopState>,
) -> Result<String, String> {
    let base_url = backend_base_url(&state)?;
    backend_extension_body(
        &state.http_client,
        &base_url,
        &required_extension_id(extension_id)?,
    )
}

#[tauri::command]
fn get_extension_definition(
    extension_id: String,
    state: State<'_, DesktopState>,
) -> Result<String, String> {
    let base_url = backend_base_url(&state)?;
    backend_extension_definition(
        &state.http_client,
        &base_url,
        &required_extension_id(extension_id)?,
    )
}

#[tauri::command]
fn set_extension_state(
    extension_id: String,
    extension_state: String,
    expected_revision: Option<u64>,
    reason: Option<String>,
    state: State<'_, DesktopState>,
) -> Result<String, String> {
    let base_url = backend_base_url(&state)?;
    let extension_id = required_extension_id(extension_id)?;
    let target = required_extension_state(extension_state)?;
    let reason = optional_trimmed(reason);
    backend_set_extension_state(
        &state.http_client,
        &base_url,
        &extension_id,
        &target,
        expected_revision,
        reason.as_deref(),
    )
}

#[tauri::command]
fn get_extension_runtime(extension_id: String, state: State<'_, DesktopState>) -> Result<String, String> {
    backend_extension_runtime(&state.http_client, &backend_base_url(&state)?, &required_extension_id(extension_id)?)
}

#[tauri::command]
fn get_extension_runs(state: State<'_, DesktopState>) -> Result<String, String> {
    backend_extension_runs(&state.http_client, &backend_base_url(&state)?)
}

#[tauri::command]
async fn invoke_extension(extension_id: String, capability_id: String, action_arguments: Value, state: State<'_, DesktopState>) -> Result<String, String> {
    // Operator invocation now executes the capability synchronously on the backend
    // instead of just parking it - a long-running tool call or one that waits
    // on elicitation can hold this call open for as long as the operator takes to
    // answer. A plain synchronous command would block Tauri's shared blocking thread
    // pool for that whole duration, starving other commands (polling extension runs,
    // answering the elicitation itself, cancelling) queued behind it on that pool - the
    // same reason `decide_action` already moved its own backend call onto
    // `spawn_blocking` under an `async fn`.
    let base_url = backend_base_url(&state)?;
    let extension_id = required_extension_id(extension_id)?;
    let capability_id = required_extension_id(capability_id)?;
    let client = state.http_client.clone();
    tauri::async_runtime::spawn_blocking(move || {
        backend_invoke_extension(&client, &base_url, &extension_id, &capability_id, action_arguments)
    }).await.map_err(|error| error.to_string())?
}

#[tauri::command]
fn answer_extension_input(run_id: String, request_id: String, answer: Value, state: State<'_, DesktopState>) -> Result<String, String> {
    backend_answer_extension_input(&state.http_client, &backend_base_url(&state)?, &required_extension_id(run_id)?, &required_extension_id(request_id)?, answer)
}

#[tauri::command]
fn write_extension_credential(extension_id: String, name: String, secret: String, state: State<'_, DesktopState>) -> Result<String, String> {
    if name.trim().is_empty() || secret.is_empty() { return Err("credential name and secret are required".to_string()); }
    backend_write_extension_credential(&state.http_client, &backend_base_url(&state)?, &required_extension_id(extension_id)?, name.trim(), &secret)
}

#[tauri::command]
fn get_extension_oauth(extension_id: String, state: State<'_, DesktopState>) -> Result<String, String> {
    backend_get_extension_oauth(&state.http_client, &backend_base_url(&state)?, &required_extension_id(extension_id)?)
}

#[tauri::command]
async fn start_extension_oauth(extension_id: String, state: State<'_, DesktopState>) -> Result<String, String> {
    let base_url = backend_base_url(&state)?;
    let extension_id = required_extension_id(extension_id)?;
    let client = state.http_client.clone();
    tauri::async_runtime::spawn_blocking(move || {
        backend_start_extension_oauth(&client, &base_url, &extension_id)
    })
    .await
    .map_err(|error| error.to_string())?
}

#[tauri::command]
async fn complete_extension_oauth(extension_id: String, code: String, oauth_state: String, state: State<'_, DesktopState>) -> Result<String, String> {
    if code.trim().is_empty() || oauth_state.trim().is_empty() {
        return Err("authorization code and state are required".to_string());
    }
    let base_url = backend_base_url(&state)?;
    let extension_id = required_extension_id(extension_id)?;
    let code = code.trim().to_string();
    let oauth_state = oauth_state.trim().to_string();
    let client = state.http_client.clone();
    tauri::async_runtime::spawn_blocking(move || {
        backend_complete_extension_oauth(&client, &base_url, &extension_id, &code, &oauth_state)
    })
    .await
    .map_err(|error| error.to_string())?
}

#[tauri::command]
async fn forget_extension_oauth(extension_id: String, state: State<'_, DesktopState>) -> Result<String, String> {
    let base_url = backend_base_url(&state)?;
    let extension_id = required_extension_id(extension_id)?;
    let client = state.http_client.clone();
    tauri::async_runtime::spawn_blocking(move || {
        backend_forget_extension_oauth(&client, &base_url, &extension_id)
    })
    .await
    .map_err(|error| error.to_string())?
}

#[tauri::command]
async fn disconnect_extension(extension_id: String, state: State<'_, DesktopState>) -> Result<String, String> {
    let base_url = backend_base_url(&state)?;
    let extension_id = required_extension_id(extension_id)?;
    let client = state.http_client.clone();
    tauri::async_runtime::spawn_blocking(move || {
        backend_disconnect_extension(&client, &base_url, &extension_id)
    })
    .await
    .map_err(|error| error.to_string())?
}

#[tauri::command]
fn list_agents(state: State<'_, DesktopState>) -> Result<String, String> {
    let base_url = backend_base_url(&state)?;
    backend_list_agents(&state.http_client, &base_url)
}

#[tauri::command]
async fn invoke_agent(profile_id: String, prompt: String, state: State<'_, DesktopState>) -> Result<String, String> {
    // A run can wait on a permission or input answer from the operator; like invoke_extension it
    // must not hold Tauri's blocking pool that answering and cancelling also need.
    let base_url = backend_base_url(&state)?;
    let client = state.http_client.clone();
    tauri::async_runtime::spawn_blocking(move || {
        backend_invoke_agent(&client, &base_url, &profile_id, &prompt)
    }).await.map_err(|error| error.to_string())?
}

#[tauri::command]
fn list_agent_tools(state: State<'_, DesktopState>) -> Result<String, String> {
    let base_url = backend_base_url(&state)?;
    backend_list_agent_tools(&state.http_client, &base_url)
}

#[tauri::command]
fn list_agent_runs(state: State<'_, DesktopState>) -> Result<String, String> {
    let base_url = backend_base_url(&state)?;
    backend_list_agent_runs(&state.http_client, &base_url)
}

#[tauri::command]
async fn cancel_agent(profile_id: String, state: State<'_, DesktopState>) -> Result<String, String> {
    let base_url = backend_base_url(&state)?;
    let client = state.http_client.clone();
    tauri::async_runtime::spawn_blocking(move || {
        backend_cancel_agent(&client, &base_url, &profile_id)
    })
    .await
    .map_err(|error| error.to_string())?
}

#[tauri::command]
fn create_agent(profile: Value, state: State<'_, DesktopState>) -> Result<String, String> {
    let base_url = backend_base_url(&state)?;
    backend_create_agent(&state.http_client, &base_url, profile)
}

#[tauri::command]
fn update_agent(
    profile_id: String,
    profile: Value,
    expected_fingerprint: String,
    state: State<'_, DesktopState>,
) -> Result<String, String> {
    let base_url = backend_base_url(&state)?;
    backend_update_agent(&state.http_client, &base_url, &profile_id, profile, &expected_fingerprint)
}

#[tauri::command]
fn delete_agent(
    profile_id: String,
    expected_fingerprint: String,
    state: State<'_, DesktopState>,
) -> Result<String, String> {
    let base_url = backend_base_url(&state)?;
    backend_delete_agent(&state.http_client, &base_url, &profile_id, &expected_fingerprint)
}

#[tauri::command]
async fn cancel_action(proposal_id: String, state: State<'_, DesktopState>) -> Result<String, String> {
    let base_url = backend_base_url(&state)?;
    let proposal_id = required_proposal_id(proposal_id)?;
    let client = state.http_client.clone();
    tauri::async_runtime::spawn_blocking(move || {
        backend_cancel_action(&client, &base_url, &proposal_id)
    })
    .await
    .map_err(|error| error.to_string())?
}

#[tauri::command]
async fn submit_text(
    text: String,
    enable_thinking: Option<bool>,
    web_search: Option<bool>,
    state: State<'_, DesktopState>,
) -> Result<String, String> {
    let trimmed = text.trim().to_owned();
    if trimmed.is_empty() {
        return Err("text input is empty".to_string());
    }
    let base_url = backend_base_url(&state)?;
    let session_id = state
        .session_id
        .lock()
        .map_err(|_| "session lock poisoned".to_string())?
        .clone();
    let client = state.http_client.clone();
    tauri::async_runtime::spawn_blocking(move || {
        submit_text_turn(&client, &base_url, &trimmed, session_id.as_deref(), enable_thinking, web_search)
    }).await.map_err(|error| error.to_string())?
}

#[tauri::command]
async fn end_handoff(session_id: String, state: State<'_, DesktopState>) -> Result<String, String> {
    let base_url = backend_base_url(&state)?;
    let client = state.http_client.clone();
    tauri::async_runtime::spawn_blocking(move || {
        backend::end_handoff(&client, &base_url, &session_id)
    })
    .await
    .map_err(|error| error.to_string())?
}

#[tauri::command]
async fn cancel_search(session_id: String, turn_id: String, state: State<'_, DesktopState>) -> Result<String, String> {
    let base_url = backend_base_url(&state)?;
    let client = state.http_client.clone();
    tauri::async_runtime::spawn_blocking(move || {
        backend::cancel_search(&client, &base_url, &session_id, &turn_id)
    }).await.map_err(|error| error.to_string())?
}

fn public_source_url(value: &str) -> Result<String, String> {
    if value.len() > 4096 || value.chars().any(|c| c.is_control() || c.is_whitespace() || c == '\\') {
        return Err("invalid source URL".into());
    }
    let url = reqwest::Url::parse(value).map_err(|_| "invalid source URL".to_string())?;
    if !matches!(url.scheme(), "http" | "https") || !url.username().is_empty() || url.password().is_some()
        || url.port().is_some() {
        return Err("public HTTP(S) source required".into());
    }
    let host = url.host_str().ok_or("missing source hostname")?.trim_end_matches('.');
    let ip_host = host.trim_start_matches('[').trim_end_matches(']');
    let public = match ip_host.parse::<std::net::IpAddr>() {
        Ok(std::net::IpAddr::V4(ip)) => {
            let [a, b, c, _] = ip.octets();
            !ip.is_private() && !ip.is_loopback() && !ip.is_link_local() && !ip.is_documentation()
                && !ip.is_broadcast() && !ip.is_multicast() && a != 0 && a < 240
                && !(a == 100 && (64..=127).contains(&b)) && !(a == 192 && b == 0 && c == 0)
                && !(a == 198 && (b == 18 || b == 19))
        }
        Ok(std::net::IpAddr::V6(ip)) => {
            let s = ip.segments();
            (s[0] & 0xe000) == 0x2000 && s[0] != 0x2002
                && !(s[0] == 0x2001 && (s[1] < 0x200 || s[1] == 0xdb8))
        }
        Err(_) => host.contains('.') && ![".localhost", ".local", ".internal", ".home", ".lan"].iter().any(|suffix| host.ends_with(suffix)),
    };
    if !public { return Err("nonpublic source destination".into()); }
    Ok(url.to_string())
}

#[tauri::command]
fn open_search_source(url: String, app: tauri::AppHandle) -> Result<(), String> {
    let url = public_source_url(&url)?;
    app.opener().open_url(url, None::<&str>).map_err(|error| error.to_string())
}

fn window_file(state: &DesktopState) -> Option<std::path::PathBuf> {
    state.backend.lock().ok().map(|manager| manager.window_file())
}

// Losing the placement is not worth an error the operator has to answer.
fn save_window(app: &tauri::AppHandle) {
    let file = app.try_state::<DesktopState>().and_then(|state| window_file(&state));
    if let (Some(main), Some(file)) = (app.get_webview_window("main"), file) {
        let _ = window::save(&main, &file);
    }
}

fn setup_tray(app: &tauri::App) -> tauri::Result<()> {
    let start = MenuItem::with_id(app, "start_backend", "Start Backend", true, None::<&str>)?;
    let stop = MenuItem::with_id(app, "stop_backend", "Stop Backend", true, None::<&str>)?;
    let show = MenuItem::with_id(app, "show_window", "Show Window", true, None::<&str>)?;
    let quit = MenuItem::with_id(app, "quit", "Quit", true, None::<&str>)?;
    let menu = Menu::with_items(app, &[&start, &stop, &show, &quit])?;
    let icon = app
        .default_window_icon()
        .expect("default window icon missing")
        .clone();

    TrayIconBuilder::new()
        .icon(icon)
        .menu(&menu)
        .show_menu_on_left_click(true)
        .on_menu_event(|app, event| match event.id.as_ref() {
            "start_backend" => {
                let state = app.state::<DesktopState>();
                let state_clone = DesktopState {
                    backend: Arc::clone(&state.backend),
                    http_client: state.http_client.clone(),
                    session_id: Arc::clone(&state.session_id),
                };
                tauri::async_runtime::spawn_blocking(move || {
                    let _ = start_backend_inner(&state_clone);
                });
            }
            "stop_backend" => {
                let state = app.state::<DesktopState>();
                let state_clone = DesktopState {
                    backend: Arc::clone(&state.backend),
                    http_client: state.http_client.clone(),
                    session_id: Arc::clone(&state.session_id),
                };
                tauri::async_runtime::spawn_blocking(move || {
                    let _ = stop_backend_inner(&state_clone);
                });
            }
            "show_window" => {
                if let Some(window) = app.get_webview_window("main") {
                    let _ = window.unminimize();
                    let _ = window.show();
                    let _ = window.set_focus();
                }
            }
            "quit" => {
                save_window(app);
                let app_handle = app.clone();
                let state = app.state::<DesktopState>();
                let state_clone = DesktopState {
                    backend: Arc::clone(&state.backend),
                    http_client: state.http_client.clone(),
                    session_id: Arc::clone(&state.session_id),
                };
                tauri::async_runtime::spawn_blocking(move || {
                    let _ = stop_backend_inner(&state_clone);
                    app_handle.exit(0);
                });
            }
            _ => {}
        })
        .build(app)?;

    Ok(())
}

pub fn run() {
    let backend =
        BackendProcessManager::new().expect("failed to initialize backend process manager");
    let http_client = Client::builder()
        .timeout(Duration::from_secs(30))
        .connect_timeout(Duration::from_secs(3))
        .build()
        .expect("failed to initialize desktop HTTP client");
    tauri::Builder::default()
        .plugin(tauri_plugin_opener::init())
        .manage(DesktopState {
            backend: Arc::new(Mutex::new(backend)),
            http_client,
            session_id: Arc::new(Mutex::new(None)),
        })
        .invoke_handler(tauri::generate_handler![
            cancel_search,
            end_handoff,
            open_search_source,
            start_backend,
            stop_backend,
            get_readiness,
            get_session_status,
            get_session_turns,
            list_conversations,
            new_conversation,
            open_conversation,
            delete_conversation,
            get_desktop_status,
            invoke_resident_ptt,
            get_wake_status,
            start_wake_monitor,
            stop_wake_monitor,
            toggle_wake_monitor,
            get_operator_config,
            write_operator_config,
            get_local_models,
            choose_local_model,
            save_local_model_settings,
            open_model_folder,
            get_profile,
            save_profile_memory,
            delete_local_model,
            search_model_hub,
            get_hub_repository,
            get_model_drafters,
            start_drafter_download,
            get_hub_token,
            save_hub_token,
            delete_hub_token,
            get_model_download,
            start_model_download,
            cancel_model_download,
            rotate_secret_store_key,
            get_action_capabilities,
            get_pending_actions,
            get_action_audit,
            propose_action,
            get_action_status,
            decide_action,
            cancel_action,
            get_extensions,
            get_extension_errors,
            get_extension_detail,
            get_extension_body,
            get_extension_definition,
            set_extension_state,
            get_extension_runtime,
            get_extension_runs,
            invoke_extension,
            answer_extension_input,
            write_extension_credential,
            get_extension_oauth,
            start_extension_oauth,
            complete_extension_oauth,
            forget_extension_oauth,
            disconnect_extension,
            list_agents,
            invoke_agent,
            list_agent_runs,
            list_agent_tools,
            cancel_agent,
            create_agent,
            update_agent,
            delete_agent,
            get_resident_voice_status,
            start_resident_voice_stream,
            stop_resident_voice_stream,
            set_resident_voice_mode,
            set_resident_voice_tts_voice,
            submit_text
        ])
        .setup(|app| {
            setup_tray(app)?;
            let file = window_file(&app.state::<DesktopState>());
            if let (Some(main), Some(file)) = (app.get_webview_window("main"), file) {
                let _ = window::restore(&main, &file);
            }
            Ok(())
        })
        .on_window_event(|window, event| {
            if let tauri::WindowEvent::CloseRequested { api, .. } = event {
                api.prevent_close();
                save_window(window.app_handle());
                let _ = window.hide();
                let app_handle = window.app_handle().clone();
                let Some(state) = window.try_state::<DesktopState>() else {
                    app_handle.exit(0);
                    return;
                };
                let state_clone = DesktopState {
                    backend: Arc::clone(&state.backend),
                    http_client: state.http_client.clone(),
                    session_id: Arc::clone(&state.session_id),
                };
                tauri::async_runtime::spawn_blocking(move || {
                    let _ = stop_backend_inner(&state_clone);
                    app_handle.exit(0);
                });
            }
        })
        .run(tauri::generate_context!())
        .expect("error while running JARVISv7 desktop host");
}

#[cfg(test)]
mod shutdown_tests {
    use super::run_shutdown_sequence;
    use std::cell::RefCell;

    #[test]
    fn stop_waits_for_session_evidence_before_killing_backend() {
        let events = RefCell::new(Vec::new());

        run_shutdown_sequence(
            || {
                events.borrow_mut().push("close");
                Err("close timeout".to_string())
            },
            || {
                events.borrow_mut().push("kill");
                Ok(())
            },
        )
        .expect_err("a pending session close must keep the backend alive");

        assert_eq!(events.into_inner(), vec!["close"]);
    }

    #[test]
    fn a_completed_close_is_followed_by_shutdown() {
        let events = RefCell::new(Vec::new());
        run_shutdown_sequence(
            || { events.borrow_mut().push("close"); Ok(()) },
            || { events.borrow_mut().push("kill"); Ok(()) },
        ).unwrap();
        assert_eq!(events.into_inner(), vec!["close", "kill"]);
    }

    #[test]
    fn citation_opener_accepts_only_public_web_destinations() {
        for url in ["file:///tmp/a", "javascript:alert(1)", "https://u:p@example.com", "http://127.1", "http://10.0.0.1",
                    "http://[::1]", "http://[::ffff:127.0.0.1]", "http://host.local", "https://example.com:8443",
                    "http://169.254.169.254", "http://100.64.0.1", "http://[2001:db8::1]"] {
            assert!(super::public_source_url(url).is_err(), "{url}");
        }
        assert!(super::public_source_url("https://example.com/search?q=test").is_ok());
        assert!(super::public_source_url("https://1.1.1.1/").is_ok());
    }
}
