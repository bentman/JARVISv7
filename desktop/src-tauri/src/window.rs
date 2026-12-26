//! Where the main window opens: where it was left, or wide and centred the first time.

use serde::{Deserialize, Serialize};
use std::fs;
use std::path::Path;
use tauri::{PhysicalPosition, PhysicalSize, WebviewWindow};

const FIRST_WIDTH: f64 = 1600.0;
const WIDE: f64 = 16.0 / 9.0;

#[derive(Serialize, Deserialize, Clone, Copy, Debug)]
struct Placement {
    x: i32,
    y: i32,
    width: u32,
    height: u32,
    maximized: bool,
}

pub fn restore(window: &WebviewWindow, file: &Path) -> tauri::Result<()> {
    let screens: Vec<_> = window
        .available_monitors()?
        .iter()
        .map(|monitor| {
            let area = monitor.work_area();
            (area.position.x, area.position.y, area.size.width, area.size.height)
        })
        .collect();
    match load(file).filter(|saved| reachable(saved, &screens)) {
        Some(saved) => {
            window.set_size(PhysicalSize::new(saved.width, saved.height))?;
            window.set_position(PhysicalPosition::new(saved.x, saved.y))?;
            if saved.maximized {
                window.maximize()?;
            }
        }
        None => {
            let monitor = match window.current_monitor()? {
                Some(monitor) => Some(monitor),
                None => window.primary_monitor()?,
            };
            if let Some(monitor) = monitor {
                let area = monitor.work_area().size;
                let (width, height) = first_size(area.width, area.height, monitor.scale_factor());
                window.set_size(PhysicalSize::new(width, height))?;
                window.center()?;
            }
        }
    }
    Ok(())
}

pub fn save(window: &WebviewWindow, file: &Path) -> Result<(), String> {
    let failed = |error: tauri::Error| error.to_string();
    // A minimised window reports a position off every screen.
    if window.is_minimized().map_err(failed)? {
        return Ok(());
    }
    let position = window.outer_position().map_err(failed)?;
    let size = window.inner_size().map_err(failed)?;
    let mut placement = Placement {
        x: position.x,
        y: position.y,
        width: size.width,
        height: size.height,
        maximized: false,
    };
    if window.is_maximized().map_err(failed)? {
        // Keep the size to return to when the window is un-maximised.
        placement = load(file).unwrap_or(placement);
        placement.maximized = true;
    }
    if let Some(folder) = file.parent() {
        fs::create_dir_all(folder).map_err(|error| error.to_string())?;
    }
    let text = serde_json::to_string(&placement).map_err(|error| error.to_string())?;
    fs::write(file, text).map_err(|error| error.to_string())
}

fn load(file: &Path) -> Option<Placement> {
    serde_json::from_str(&fs::read_to_string(file).ok()?).ok()
}

/// Whether the title bar would be on a screen; monitors come and go between runs.
fn reachable(saved: &Placement, screens: &[(i32, i32, u32, u32)]) -> bool {
    let (x, y) = (saved.x + (saved.width / 2) as i32, saved.y + 10);
    screens.iter().any(|&(left, top, width, height)| {
        x >= left && x < left + width as i32 && y >= top && y < top + height as i32
    })
}

/// A 16:9 window that leaves a margin on the screen it opens on.
fn first_size(screen_width: u32, screen_height: u32, scale: f64) -> (u32, u32) {
    let width = (FIRST_WIDTH * scale)
        .min(f64::from(screen_width) * 0.92)
        .min(f64::from(screen_height) * 0.88 * WIDE);
    (width.round() as u32, (width / WIDE).round() as u32)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_saved_window_opens_only_where_it_can_be_reached() {
        let screens = [(0, 0, 1920, 1040)];
        let mut saved = Placement { x: 100, y: 50, width: 1600, height: 900, maximized: false };
        assert!(reachable(&saved, &screens));
        saved.x = 2600;
        assert!(!reachable(&saved, &screens), "its monitor is gone");
    }

    #[test]
    fn the_first_window_is_wide_and_fits_the_screen() {
        assert_eq!(first_size(2560, 1400, 1.0), (1600, 900));
        let (width, height) = first_size(1366, 728, 1.0);
        assert!(width <= 1366 && height <= 728 && (width * 9).abs_diff(height * 16) < 16);
    }
}
