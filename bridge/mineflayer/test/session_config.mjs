// A complete hello config as the Python client sends it (values here are test values).
export const TEST_CONFIG = {
  camera: { fov_deg: 70, width: 1280, height: 720 },
  los: { grid_w: 24, grid_h: 14, max_dist: 48, budget: 256, surface_every_ticks: 1, max_void_rays: 16 },
  render: { entity_base: 64, entity_scaling: 5.0, block_entity_distance: 64 },
  f3: { targeted_range: 20, open: true, day_ticks: 24000 },
  smoothing: { max_deg_per_tick: 12, max_accel_deg_per_tick2: 2.4, tolerance_deg: 0.05, quantum_deg: 0.15, max_ticks: 100 },
  windows: { sound_ticks: 60, chat_ticks: 200 },
  player: { eye_height: 1.62, eye_height_sneaking: 1.27, block_reach: 4.5, entity_reach: 3.0, use_repeat_ticks: 4, dig_cooldown_ticks: 5 },
  world: { min_y: 0, max_y: 255, render_distance_min: 2, render_distance_max: 32, time_packet_ticks: 20 },
  freeze: { watchdog_ticks: 40 },
  pie: { refresh_ticks: 20 }
}
