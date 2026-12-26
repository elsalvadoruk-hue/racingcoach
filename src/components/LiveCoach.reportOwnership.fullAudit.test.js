import React from 'react';
import { act, render } from '@testing-library/react';
import LiveCoach from './LiveCoach';
import { GameContext } from '../lib/gameContext';
import * as radioEffect from '../radioEffect';

// Exact public supported synthetic-current registered pit_soon response and
// selected clip. Variants below are declared protocol fixtures, not recordings.
const registered = {
  "id": "report:pit_soon",
  "slice": "03:fuel_pit",
  "key": "pit_soon",
  "game": "iracing",
  "evidence": "SYNTHETIC_SUPPORTED_CURRENT_PRODUCER_REGISTERED",
  "fixture_fields": "ALL; no recorded/source promotion",
  "input_sample": {
    "session_time": 100.1,
    "session_num": 0,
    "session_state": 4,
    "session_flags": 0,
    "on_track": true,
    "is_replay": false,
    "on_pit_road": false,
    "car_left_right": 1,
    "speed_mps": 40.0,
    "brake": 0.0,
    "throttle": 0.9,
    "steering_rad": 0.0,
    "lap_number": 4,
    "lap_completed": 3,
    "distance_pct": 0.5,
    "lap_last_s": 100.0,
    "lap_best_s": 99.0,
    "class_position": 2,
    "position": 2,
    "incidents": 0,
    "engine_warnings": 0,
    "pit_service_status": 0,
    "fuel_l": 9.0
  },
  "input_race": {
    "game": "iracing",
    "session_type": "Race",
    "state": 4,
    "flags": 0,
    "total_laps": 10,
    "time_remaining_s": null,
    "player_idx": 1,
    "tank_capacity_l": 30.0,
    "sample_time": 100.1,
    "cars": [
      {
        "idx": 0,
        "name": "Synthetic 0",
        "class_id": 10,
        "position": 1,
        "class_position": 1,
        "lap_completed": 3,
        "distance_pct": 0.8,
        "last_lap_s": 99.0,
        "on_pit_road": false,
        "track_surface": 3
      },
      {
        "idx": 1,
        "name": "Synthetic 1",
        "class_id": 10,
        "position": 2,
        "class_position": 2,
        "lap_completed": 3,
        "distance_pct": 0.5,
        "last_lap_s": 100.0,
        "on_pit_road": false,
        "track_surface": 3
      },
      {
        "idx": 2,
        "name": "Synthetic 2",
        "class_id": 10,
        "position": 3,
        "class_position": 3,
        "lap_completed": 3,
        "distance_pct": 0.48,
        "last_lap_s": 98.0,
        "on_pit_road": false,
        "track_surface": 3
      }
    ]
  },
  "source_clock_s": 100.1,
  "host_now": 1000100.1,
  "source_sha256": "b80c76fa86c208103bf912ca92abdf3e7a72a59bcbf663b92dde6acad0c54324",
  "current_wire": {
    "type": "spotter",
    "active": true,
    "state": null,
    "profile": "UNKNOWN",
    "profile_reason": "MISSING_LAYOUT_IDENTITY",
    "policy_version": "oval-overlap-v1",
    "sent_at": 1000100.1,
    "raw_state": 1,
    "run_id": "4dab90ca-717e-42e9-ae64-0878823cca31",
    "occupied": false,
    "serial": 0,
    "events": [],
    "current_key": null,
    "current_audio_key": null,
    "state_label": "주변 차량 겹침 없음",
    "link_state": null,
    "game": "iracing",
    "radio": {
      "events": [],
      "quiet": true,
      "brief_quiet": true,
      "serial": 0,
      "run_id": "4dab90ca-717e-42e9-ae64-0878823cca31",
      "lap_window": {
        "traffic": "REAR_ONLY",
        "basis": "measured_numeric_brief",
        "single_lap": false,
        "preparable": false,
        "strict_safe": false,
        "safe": false
      },
      "speech_window_s": null,
      "speech_learned_laps": 0,
      "workload_in_s": null,
      "speech_hold_s": 1.0,
      "lap_workload_in_s": null,
      "source_age_s": 0.0,
      "corner_in_s": null,
      "brief_workload_in_s": null,
      "session_time": 100.1,
      "lap_number": 4,
      "distance_pct": 0.5,
      "connected": true,
      "history": [],
      "capabilities": {
        "flags": true,
        "laps": true,
        "traffic": true,
        "pit_box": false,
        "pit_service": true,
        "engine": true,
        "pit_speed": false,
        "position": true,
        "briefing": true,
        "remaining": false
      },
      "traffic": {
        "available": true,
        "source_time": 100.1,
        "preparation_reason": null,
        "ahead": null,
        "behind": {
          "idx": 2,
          "name": "Synthetic 2",
          "class_name": null,
          "side": "behind",
          "kind": "same_class",
          "gap_estimate_s": 2.0,
          "close": false,
          "close_key": null,
          "approaching": false,
          "catch_estimate_s": null,
          "time_gap_s": null,
          "gap_source": "PACE_ESTIMATE",
          "observed_at": 100.1,
          "position_samples": 1,
          "timing_samples": 0,
          "preparation_reason": "PASSAGE_HISTORY_WARMUP",
          "call_key": null
        },
        "nearby": [
          {
            "idx": 2,
            "name": "Synthetic 2",
            "class_name": null,
            "side": "behind",
            "kind": "same_class",
            "gap_estimate_s": 2.0,
            "close": false,
            "close_key": null,
            "approaching": false,
            "catch_estimate_s": null,
            "time_gap_s": null,
            "gap_source": "PACE_ESTIMATE",
            "observed_at": 100.1,
            "position_samples": 1,
            "timing_samples": 0,
            "preparation_reason": "PASSAGE_HISTORY_WARMUP",
            "call_key": null
          }
        ]
      },
      "hazards": [],
      "pit_box": {
        "distance_estimate_m": null,
        "ready": false,
        "reason": "피트 진입 대기",
        "enabled": false
      }
    },
    "settings": {
      "voice": "Fenrir",
      "formation_calls": 5,
      "repeat_seconds": 3.0,
      "clear_delay": 0.15,
      "traffic_enabled": true,
      "pit_box_enabled": false
    },
    "banter_shadow": [],
    "oval_shadow": [],
    "drill": {
      "active": false,
      "serial": 0,
      "events": []
    }
  },
  "energy_inputs": [],
  "slip_shadow_enabled": false,
  "units": {
    "session_time": "s",
    "fuel_l": "L",
    "speed_mps": "m/s",
    "steering_rad": "rad"
  },
  "producer": "LiveTelemetry/LiveViews -> RaceEngineer.view/candidates/select",
  "view": {
    "active": true,
    "session_type": "Race",
    "state": 4,
    "fuel_evidence": {
      "basis": "RECENT_OBSERVED_RANGE",
      "observed_laps": 3,
      "state": "OBSERVED",
      "consumption_range": [
        2.0,
        2.0
      ],
      "reach_range": [
        4.5,
        4.5
      ],
      "finish_margin_range": [
        -4.0,
        -4.0
      ],
      "additional_range": [
        5.0,
        5.0
      ],
      "extra_lap_additional_range": null,
      "verdict": "SHORT",
      "median": 2.0,
      "spread_pct": 0.0
    },
    "finish_state_pending": false,
    "flags": 0,
    "class_position": 2.0,
    "observed_class_position": 2.0,
    "position_status": {
      "class_position": 2.0,
      "observed_class_position": 2.0,
      "reason_code": "SCORING_PROGRESS_CHECKED",
      "progress_rank_min": 2,
      "progress_rank_max": 2,
      "unknown_cars": 0,
      "age_s": 0.0
    },
    "position_source": "SCORING_PROGRESS_CHECKED",
    "time_remaining_s": null,
    "pace_s": 100.0,
    "pace_samples": 3,
    "ahead": {
      "idx": 0,
      "name": "Synthetic 0",
      "class_id": 10,
      "position": 1,
      "class_position": 1,
      "lap_completed": 3,
      "distance_pct": 0.8,
      "last_lap_s": 99.0,
      "on_pit_road": false,
      "track_surface": 3,
      "pace_s": 99.0,
      "pace_samples": 3,
      "gap_reportable": true,
      "rival_position_fresh": true,
      "stint_laps": null,
      "stint_since": null,
      "stops": null,
      "gap_estimate_s": 30.0,
      "gap_source": "PACE_ESTIMATE",
      "direct_gap_s": null,
      "direct_gap_source": null,
      "direct_gap_difference_s": null,
      "position_source": null,
      "position_age_s": null,
      "pace_advantage_s": 1.0,
      "lap_difference": 0.3,
      "gap_evidence_valid": false,
      "gap_trend": null,
      "gap_at_line_s": null,
      "gap_start_s": null,
      "gap_change_s_per_lap": null,
      "gap_observations": 0,
      "trend_lap": null
    },
    "behind": {
      "idx": 2,
      "name": "Synthetic 2",
      "class_id": 10,
      "position": 3,
      "class_position": 3,
      "lap_completed": 3,
      "distance_pct": 0.48,
      "last_lap_s": 98.0,
      "on_pit_road": false,
      "track_surface": 3,
      "pace_s": 98.0,
      "pace_samples": 3,
      "gap_reportable": true,
      "rival_position_fresh": true,
      "stint_laps": null,
      "stint_since": null,
      "stops": null,
      "gap_estimate_s": 2.0,
      "gap_source": "PACE_ESTIMATE",
      "direct_gap_s": null,
      "direct_gap_source": null,
      "direct_gap_difference_s": null,
      "position_source": null,
      "position_age_s": null,
      "pace_advantage_s": 2.0,
      "lap_difference": -0.02,
      "gap_evidence_valid": false,
      "gap_trend": null,
      "gap_at_line_s": null,
      "gap_start_s": null,
      "gap_change_s_per_lap": null,
      "gap_observations": 0,
      "trend_lap": null
    },
    "other_class_traffic": [],
    "traffic_status": "CURRENT",
    "traffic_reason": null,
    "speech_window_s": null,
    "speech_learned_laps": 0,
    "class_cars": [
      {
        "idx": 0,
        "name": "Synthetic 0",
        "class_id": 10,
        "position": 1,
        "class_position": 1,
        "lap_completed": 3,
        "distance_pct": 0.8,
        "last_lap_s": 99.0,
        "on_pit_road": false,
        "track_surface": 3,
        "pace_s": 99.0,
        "pace_samples": 3,
        "gap_reportable": true,
        "rival_position_fresh": true,
        "stint_laps": null,
        "stint_since": null,
        "stops": null,
        "gap_estimate_s": 30.0,
        "gap_source": "PACE_ESTIMATE",
        "direct_gap_s": null,
        "direct_gap_source": null,
        "direct_gap_difference_s": null,
        "position_source": null,
        "position_age_s": null,
        "pace_advantage_s": 1.0,
        "lap_difference": 0.3
      },
      {
        "idx": 1,
        "name": "Synthetic 1",
        "class_id": 10,
        "position": 2,
        "class_position": 2,
        "lap_completed": 3,
        "distance_pct": 0.5,
        "last_lap_s": 100.0,
        "on_pit_road": false,
        "track_surface": 3,
        "pace_s": 100.0,
        "pace_samples": 3,
        "gap_reportable": false,
        "rival_position_fresh": true,
        "stint_laps": null,
        "stint_since": null,
        "stops": null,
        "gap_estimate_s": 0.0,
        "gap_source": "PACE_ESTIMATE",
        "direct_gap_s": null,
        "direct_gap_source": null,
        "direct_gap_difference_s": null,
        "position_source": null,
        "position_age_s": null,
        "pace_advantage_s": 0.0,
        "lap_difference": 0.0
      },
      {
        "idx": 2,
        "name": "Synthetic 2",
        "class_id": 10,
        "position": 3,
        "class_position": 3,
        "lap_completed": 3,
        "distance_pct": 0.48,
        "last_lap_s": 98.0,
        "on_pit_road": false,
        "track_surface": 3,
        "pace_s": 98.0,
        "pace_samples": 3,
        "gap_reportable": true,
        "rival_position_fresh": true,
        "stint_laps": null,
        "stint_since": null,
        "stops": null,
        "gap_estimate_s": 2.0,
        "gap_source": "PACE_ESTIMATE",
        "direct_gap_s": null,
        "direct_gap_source": null,
        "direct_gap_difference_s": null,
        "position_source": null,
        "position_age_s": null,
        "pace_advantage_s": 2.0,
        "lap_difference": -0.02
      }
    ],
    "remaining_laps": 6.5,
    "finish_method": "LAP_LIMIT",
    "race_fraction": 0.35,
    "fuel_l": 9.0,
    "fuel_l_per_lap": 2.0,
    "fuel_observed_laps": 3,
    "fuel_laps": 4.5,
    "reserve_laps": 0.5,
    "fuel_to_add_l": 5.0,
    "fuel_finish_shortfall_l": 4.0,
    "fuel_reserve_l": 1.0,
    "fuel_target_l_per_lap": 1.385,
    "fuel_save_mode": "finish",
    "fuel_save_target_l_per_lap": null,
    "fuel_goal_distance_laps": 6.5,
    "fuel_goal_save_pct": 30.8,
    "fuel_save_pct": 30.8,
    "fuel_save_feasible": false,
    "tank_capacity_l": 30.0,
    "multiple_stops_needed": false,
    "stops_needed": 1,
    "fuel_run_dry": false,
    "fuel_next_stop_l": 5.0,
    "fuel_next_stop_longer_l": null,
    "finish_laps_to_go": 7,
    "finish_crossing_lap": 10,
    "finish_total_laps": null,
    "finish_may_extend": false,
    "finish_may_shorten": false,
    "finish_leader_margin_s": null,
    "finish_own_margin_s": null,
    "finish_leader_stop_s": null,
    "fuel_next_stop_full": false,
    "pit_loss_s": null,
    "rejoin_class_position_estimate": null,
    "rejoin_close": null,
    "own_stint_laps": null,
    "own_stops": null,
    "estimate_notice": "간격은 랩 진행 거리와 페이스로 환산한 추정입니다. 복귀 순위는 상대 피트·추월·교통 변화를 포함하지 않습니다.",
    "pit_transit_loss_s": null,
    "pit_stall_estimate_s": null,
    "pit_stall_range_s": null,
    "pit_loss_range_s": null,
    "pit_transit_samples": 0,
    "pit_transit_evidence": [],
    "pit_learning_rejected_reason": null,
    "pit_service_supported": true,
    "pit_service_unknown_reason": null,
    "pit_loss_auto_s": null,
    "fuel_rate_lps": null,
    "tyre_wear_pct_per_lap": null,
    "tyre_laps_on_set": null,
    "tyre_stints_on_set": null,
    "tyre_decision": "keep",
    "tyre_parts": [
      [
        "tyre_keep",
        {}
      ]
    ],
    "pit_rule": null,
    "pit_rule_source": null,
    "game": "iracing",
    "mandatory_stops_remaining": 0,
    "planned_stop_before_finish": false,
    "race_plan": {
      "run_id": "4dab90ca-717e-42e9-ae64-0878823cca31"
    },
    "pit_loss_source": null,
    "fuel_last_lap": null
  },
  "produced_keys": [
    "pit_soon",
    "pit_window"
  ],
  "candidates": [
    {
      "key": "pit_soon",
      "engineer": "strategy",
      "text": "피트까지 약 다섯 랩입니다. 피트 입구를 봐 두세요.",
      "priority": 2,
      "decision_id": "3304898dd59547bab859aeb0f24d811d",
      "decision_owner": [
        "9f433a5701b04eb497c86ec4283bf2d2",
        "4dab90ca-717e-42e9-ae64-0878823cca31",
        "iracing",
        0
      ],
      "token": "pit_soon",
      "cooldown": 900,
      "short_text": null,
      "speech_key": null,
      "spoken_text": "피트까지 약 다섯 랩입니다. 피트 입구를 봐 두세요.",
      "speech_text": "피트까지 약 다섯 랩입니다. 피트 입구를 봐 두세요.",
      "speech_specs": [
        [
          "phrase",
          "pit_soon",
          {}
        ]
      ],
      "part_categories": [
        "pitwall.pit_prepare"
      ]
    },
    {
      "key": "pit_window",
      "engineer": "strategy",
      "text": "지금부터는 한 번 급유로 끝까지 갑니다.",
      "priority": 1,
      "decision_id": "2d5fffd93fc543148b2de592401edbb8",
      "decision_owner": [
        "9f433a5701b04eb497c86ec4283bf2d2",
        "4dab90ca-717e-42e9-ae64-0878823cca31",
        "iracing",
        0
      ],
      "token": "pit_window",
      "cooldown": 7200,
      "short_text": null,
      "speech_key": null,
      "spoken_text": "지금부터는 한 번 급유로 끝까지 갑니다.",
      "speech_text": "지금부터는 한 번 급유로 끝까지 갑니다.",
      "speech_specs": [
        [
          "phrase",
          "pit_window_open",
          {}
        ]
      ],
      "part_categories": [
        "pitwall.pit_prepare"
      ]
    }
  ],
  "route": "/api/live-coach/reports",
  "request": {
    "level": "all",
    "speak": true,
    "basic_spotter": false,
    "hold_enabled": false,
    "alerts": {
      "tyres": false,
      "fuel_critical": false,
      "fuel_short": false,
      "race_stage": false,
      "battle": false,
      "class_traffic": false,
      "race_pit_target": false,
      "reserve": false,
      "rival_pit": false,
      "energy_save": false,
      "energy_status": false,
      "pit_cycle": false,
      "race_coast": false,
      "finish_distance": false,
      "learned_chain": false,
      "race_limits": false,
      "energy_critical": false,
      "arb": false,
      "pressure": false,
      "abs": false,
      "race_pack": false,
      "race_tire_push": false,
      "fuel_defence": false,
      "halfway": false,
      "rejoin": false,
      "race_energy_plan": false,
      "reminder": false,
      "tc": false,
      "fuel_plan": false,
      "damage": false,
      "race_rejoin": false,
      "feedback": false,
      "energy_lap": false,
      "learned_technique": false,
      "bbal": false,
      "lap_summary": false,
      "race_catch_zone": false,
      "pit_prepare": true,
      "wing": false,
      "corner": false,
      "learned_impact": false,
      "weather": false
    }
  },
  "http": 200,
  "body": {
    "pit_wall": {
      "active": true,
      "session_type": "Race",
      "state": 4,
      "fuel_evidence": {
        "basis": "RECENT_OBSERVED_RANGE",
        "observed_laps": 3,
        "state": "OBSERVED",
        "consumption_range": [
          2.0,
          2.0
        ],
        "reach_range": [
          4.5,
          4.5
        ],
        "finish_margin_range": [
          -4.0,
          -4.0
        ],
        "additional_range": [
          5.0,
          5.0
        ],
        "extra_lap_additional_range": null,
        "verdict": "SHORT",
        "median": 2.0,
        "spread_pct": 0.0
      },
      "finish_state_pending": false,
      "flags": 0,
      "class_position": 2.0,
      "observed_class_position": 2.0,
      "position_status": {
        "class_position": 2.0,
        "observed_class_position": 2.0,
        "reason_code": "SCORING_PROGRESS_CHECKED",
        "progress_rank_min": 2,
        "progress_rank_max": 2,
        "unknown_cars": 0,
        "age_s": 0.0
      },
      "position_source": "SCORING_PROGRESS_CHECKED",
      "time_remaining_s": null,
      "pace_s": 100.0,
      "pace_samples": 3,
      "ahead": {
        "idx": 0,
        "name": "Synthetic 0",
        "class_id": 10,
        "position": 1,
        "class_position": 1,
        "lap_completed": 3,
        "distance_pct": 0.8,
        "last_lap_s": 99.0,
        "on_pit_road": false,
        "track_surface": 3,
        "pace_s": 99.0,
        "pace_samples": 3,
        "gap_reportable": true,
        "rival_position_fresh": true,
        "stint_laps": null,
        "stint_since": null,
        "stops": null,
        "gap_estimate_s": 30.0,
        "gap_source": "PACE_ESTIMATE",
        "direct_gap_s": null,
        "direct_gap_source": null,
        "direct_gap_difference_s": null,
        "position_source": null,
        "position_age_s": null,
        "pace_advantage_s": 1.0,
        "lap_difference": 0.3,
        "gap_evidence_valid": false,
        "gap_trend": null,
        "gap_at_line_s": null,
        "gap_start_s": null,
        "gap_change_s_per_lap": null,
        "gap_observations": 0,
        "trend_lap": null
      },
      "behind": {
        "idx": 2,
        "name": "Synthetic 2",
        "class_id": 10,
        "position": 3,
        "class_position": 3,
        "lap_completed": 3,
        "distance_pct": 0.48,
        "last_lap_s": 98.0,
        "on_pit_road": false,
        "track_surface": 3,
        "pace_s": 98.0,
        "pace_samples": 3,
        "gap_reportable": true,
        "rival_position_fresh": true,
        "stint_laps": null,
        "stint_since": null,
        "stops": null,
        "gap_estimate_s": 2.0,
        "gap_source": "PACE_ESTIMATE",
        "direct_gap_s": null,
        "direct_gap_source": null,
        "direct_gap_difference_s": null,
        "position_source": null,
        "position_age_s": null,
        "pace_advantage_s": 2.0,
        "lap_difference": -0.02,
        "gap_evidence_valid": false,
        "gap_trend": null,
        "gap_at_line_s": null,
        "gap_start_s": null,
        "gap_change_s_per_lap": null,
        "gap_observations": 0,
        "trend_lap": null
      },
      "other_class_traffic": [],
      "traffic_status": "CURRENT",
      "traffic_reason": null,
      "speech_window_s": null,
      "speech_learned_laps": 0,
      "class_cars": [
        {
          "idx": 0,
          "name": "Synthetic 0",
          "class_id": 10,
          "position": 1,
          "class_position": 1,
          "lap_completed": 3,
          "distance_pct": 0.8,
          "last_lap_s": 99.0,
          "on_pit_road": false,
          "track_surface": 3,
          "pace_s": 99.0,
          "pace_samples": 3,
          "gap_reportable": true,
          "rival_position_fresh": true,
          "stint_laps": null,
          "stint_since": null,
          "stops": null,
          "gap_estimate_s": 30.0,
          "gap_source": "PACE_ESTIMATE",
          "direct_gap_s": null,
          "direct_gap_source": null,
          "direct_gap_difference_s": null,
          "position_source": null,
          "position_age_s": null,
          "pace_advantage_s": 1.0,
          "lap_difference": 0.3
        },
        {
          "idx": 1,
          "name": "Synthetic 1",
          "class_id": 10,
          "position": 2,
          "class_position": 2,
          "lap_completed": 3,
          "distance_pct": 0.5,
          "last_lap_s": 100.0,
          "on_pit_road": false,
          "track_surface": 3,
          "pace_s": 100.0,
          "pace_samples": 3,
          "gap_reportable": false,
          "rival_position_fresh": true,
          "stint_laps": null,
          "stint_since": null,
          "stops": null,
          "gap_estimate_s": 0.0,
          "gap_source": "PACE_ESTIMATE",
          "direct_gap_s": null,
          "direct_gap_source": null,
          "direct_gap_difference_s": null,
          "position_source": null,
          "position_age_s": null,
          "pace_advantage_s": 0.0,
          "lap_difference": 0.0
        },
        {
          "idx": 2,
          "name": "Synthetic 2",
          "class_id": 10,
          "position": 3,
          "class_position": 3,
          "lap_completed": 3,
          "distance_pct": 0.48,
          "last_lap_s": 98.0,
          "on_pit_road": false,
          "track_surface": 3,
          "pace_s": 98.0,
          "pace_samples": 3,
          "gap_reportable": true,
          "rival_position_fresh": true,
          "stint_laps": null,
          "stint_since": null,
          "stops": null,
          "gap_estimate_s": 2.0,
          "gap_source": "PACE_ESTIMATE",
          "direct_gap_s": null,
          "direct_gap_source": null,
          "direct_gap_difference_s": null,
          "position_source": null,
          "position_age_s": null,
          "pace_advantage_s": 2.0,
          "lap_difference": -0.02
        }
      ],
      "remaining_laps": 6.5,
      "finish_method": "LAP_LIMIT",
      "race_fraction": 0.35,
      "fuel_l": 9.0,
      "fuel_l_per_lap": 2.0,
      "fuel_observed_laps": 3,
      "fuel_laps": 4.5,
      "reserve_laps": 0.5,
      "fuel_to_add_l": 5.0,
      "fuel_finish_shortfall_l": 4.0,
      "fuel_reserve_l": 1.0,
      "fuel_target_l_per_lap": 1.385,
      "fuel_save_mode": "finish",
      "fuel_save_target_l_per_lap": null,
      "fuel_goal_distance_laps": 6.5,
      "fuel_goal_save_pct": 30.8,
      "fuel_save_pct": 30.8,
      "fuel_save_feasible": false,
      "tank_capacity_l": 30.0,
      "multiple_stops_needed": false,
      "stops_needed": 1,
      "fuel_run_dry": false,
      "fuel_next_stop_l": 5.0,
      "fuel_next_stop_longer_l": null,
      "finish_laps_to_go": 7,
      "finish_crossing_lap": 10,
      "finish_total_laps": null,
      "finish_may_extend": false,
      "finish_may_shorten": false,
      "finish_leader_margin_s": null,
      "finish_own_margin_s": null,
      "finish_leader_stop_s": null,
      "fuel_next_stop_full": false,
      "pit_loss_s": null,
      "rejoin_class_position_estimate": null,
      "rejoin_close": null,
      "own_stint_laps": null,
      "own_stops": null,
      "estimate_notice": "간격은 랩 진행 거리와 페이스로 환산한 추정입니다. 복귀 순위는 상대 피트·추월·교통 변화를 포함하지 않습니다.",
      "pit_transit_loss_s": null,
      "pit_stall_estimate_s": null,
      "pit_stall_range_s": null,
      "pit_loss_range_s": null,
      "pit_transit_samples": 0,
      "pit_transit_evidence": [],
      "pit_learning_rejected_reason": null,
      "pit_service_supported": true,
      "pit_service_unknown_reason": null,
      "pit_loss_auto_s": null,
      "fuel_rate_lps": null,
      "tyre_wear_pct_per_lap": null,
      "tyre_laps_on_set": null,
      "tyre_stints_on_set": null,
      "tyre_decision": "keep",
      "tyre_parts": [
        [
          "tyre_keep",
          {}
        ]
      ],
      "pit_rule": null,
      "pit_rule_source": null,
      "game": "iracing",
      "mandatory_stops_remaining": 0,
      "planned_stop_before_finish": false,
      "race_plan": {
        "run_id": "4dab90ca-717e-42e9-ae64-0878823cca31"
      },
      "pit_loss_source": null,
      "fuel_last_lap": null
    },
    "report": {
      "note": {
        "id": "74f6e89e-1d58-4fd7-b728-c8f04e08ec4f",
        "created_at": 1797030029.9813979,
        "updated_at": 1797030029.9875286,
        "text": "자동 보고 · 전략 엔지니어",
        "original_text": "자동 보고 · 전략 엔지니어",
        "reply": "피트까지 약 다섯 랩입니다. 피트 입구를 봐 두세요.",
        "source": "AUTO_REPORT",
        "reply_source": "MEASURED",
        "service_error": "",
        "feelings": [],
        "context": {
          "connected": true,
          "game": "iracing",
          "identity": {
            "game": "iracing",
            "track_path": "synthetic-circuit",
            "car_path": "synthetic-gt3",
            "track_name": "Synthetic",
            "car_name": "Synthetic",
            "session_num": 0
          },
          "snapshot": {
            "session_time": 100.1,
            "session_num": 0,
            "session_state": 4,
            "session_flags": 0,
            "on_track": true,
            "is_replay": false,
            "on_pit_road": false,
            "car_left_right": 1,
            "speed_mps": 40.0,
            "brake": 0.0,
            "throttle": 0.9,
            "steering_rad": 0.0,
            "lap_number": 4,
            "lap_completed": 3,
            "distance_pct": 0.5,
            "lap_last_s": 100.0,
            "lap_best_s": 99.0,
            "class_position": 2,
            "position": 2,
            "incidents": 0,
            "engine_warnings": 0,
            "pit_service_status": 0,
            "fuel_l": 9.0,
            "rpm": null,
            "clutch": null,
            "abs_active": null,
            "tc_active": null,
            "input_sample_time_s": 100.1,
            "input_gap_s": 0.1,
            "input_fresh": true,
            "input_retransmitted": false,
            "input_held": false,
            "input_stale": false,
            "input_rewound": false,
            "input_after_gap": false,
            "speech_window_s": null,
            "workload_in_s": null,
            "brief_workload_in_s": null,
            "corner_in_s": null,
            "speech_learned_laps": 0,
            "lap_workload_in_s": null,
            "lap_preparation_ready": false,
            "speech_hold_s": 1.0,
            "fuel_l_per_lap": 2.0,
            "fuel_consumption_samples": [
              2.0,
              2.0,
              2.0
            ],
            "position_confirmed": 2.0,
            "wall_time": 1000100.1,
            "run_id": "4dab90ca-717e-42e9-ae64-0878823cca31"
          },
          "captured_at": 1000100.1,
          "pit_tire_compounds": [],
          "fuel_l_per_lap": 2.0,
          "fuel_avg_l_per_lap": 2.0,
          "fuel_observed_laps": 3,
          "fuel_feedback": [],
          "wheel_observation": {
            "supported": false,
            "available": false,
            "reason": "iRacing 타이어 값은 실시간 예열 측정으로 사용하지 않습니다.",
            "wheels": []
          },
          "corner_coach": {
            "available": false,
            "reason": "이 차량·트랙의 구간 정의가 없습니다. 주행 파일을 한 번 분석하면 다음 주행부터 구간별로 비교합니다.",
            "corner_count": 0,
            "reference_corners": 0,
            "reference_basis": "같은 실행·레이아웃·타이어 스틴트·컴파운드·노면에서 연료·온도·진입 속도가 비교 가능한 통과",
            "comparison_skipped_reason": null,
            "last_lap": null,
            "last_corner": null,
            "focus": null
          },
          "driving_learning": {
            "state": "WAITING",
            "observations": 0,
            "eligible": 0
          },
          "slip_shadow": {
            "mode": "LIVE_SHADOW",
            "run_id": null,
            "generation": 3,
            "processed_windows": 0,
            "rows": 0,
            "dropped": 0,
            "stale_results": 0,
            "failure": null,
            "producer": {},
            "safety": {},
            "latest": null,
            "live_enabled": false,
            "learning_eligible": false
          },
          "slip_question": null,
          "slip_question_scope": {
            "run_id": null,
            "game": "iracing",
            "generation": 3,
            "producer_generation": null,
            "practical_stint_id": null,
            "lap": null,
            "corner_id": null,
            "observed_at": null,
            "distance_pct": null,
            "next_corner_pct": null,
            "corner_in_progress": true
          },
          "controls": {
            "ready": false,
            "evidence_unit": "eligible_pass",
            "passes": [],
            "laps": [],
            "settings": {
              "brake_bias": null,
              "abs_setting": null,
              "tc_setting": null
            },
            "advice": [],
            "brake_s": 0,
            "abs_observed_s": 0,
            "abs_s": 0,
            "abs_duty_pct": null,
            "generation": 1
          },
          "control_recommendation": null,
          "setup_controls": {
            "ready": false,
            "advice": [],
            "capabilities": {}
          },
          "radio": {
            "briefing": "이번 트랙 레이스 브리핑입니다. 총 10랩 경기입니다. 현재 클래스 순위 표시는 2위입니다. 연료 9.0리터입니다. 출발 신호와 페이스랩 지시는 게임에서 확인하세요.",
            "capabilities": {
              "flags": true,
              "laps": true,
              "traffic": true,
              "pit_box": false,
              "pit_service": true,
              "engine": true,
              "pit_speed": false,
              "position": true,
              "briefing": true,
              "remaining": false
            },
            "pit_speed_limit_kph": null,
            "recent_laps": [],
            "history": []
          },
          "pit_wall": {
            "active": true,
            "session_type": "Race",
            "state": 4,
            "fuel_evidence": {
              "basis": "RECENT_OBSERVED_RANGE",
              "observed_laps": 3,
              "state": "OBSERVED",
              "consumption_range": [
                2.0,
                2.0
              ],
              "reach_range": [
                4.5,
                4.5
              ],
              "finish_margin_range": [
                -4.0,
                -4.0
              ],
              "additional_range": [
                5.0,
                5.0
              ],
              "extra_lap_additional_range": null,
              "verdict": "SHORT",
              "median": 2.0,
              "spread_pct": 0.0
            },
            "finish_state_pending": false,
            "flags": 0,
            "class_position": 2.0,
            "observed_class_position": 2.0,
            "position_status": {
              "class_position": 2.0,
              "observed_class_position": 2.0,
              "reason_code": "SCORING_PROGRESS_CHECKED",
              "progress_rank_min": 2,
              "progress_rank_max": 2,
              "unknown_cars": 0,
              "age_s": 0.0
            },
            "position_source": "SCORING_PROGRESS_CHECKED",
            "time_remaining_s": null,
            "pace_s": 100.0,
            "pace_samples": 3,
            "ahead": {
              "idx": 0,
              "name": "Synthetic 0",
              "class_id": 10,
              "position": 1,
              "class_position": 1,
              "lap_completed": 3,
              "distance_pct": 0.8,
              "last_lap_s": 99.0,
              "on_pit_road": false,
              "track_surface": 3,
              "pace_s": 99.0,
              "pace_samples": 3,
              "gap_reportable": true,
              "rival_position_fresh": true,
              "stint_laps": null,
              "stint_since": null,
              "stops": null,
              "gap_estimate_s": 30.0,
              "gap_source": "PACE_ESTIMATE",
              "direct_gap_s": null,
              "direct_gap_source": null,
              "direct_gap_difference_s": null,
              "position_source": null,
              "position_age_s": null,
              "pace_advantage_s": 1.0,
              "lap_difference": 0.3,
              "gap_evidence_valid": false,
              "gap_trend": null,
              "gap_at_line_s": null,
              "gap_start_s": null,
              "gap_change_s_per_lap": null,
              "gap_observations": 0,
              "trend_lap": null
            },
            "behind": {
              "idx": 2,
              "name": "Synthetic 2",
              "class_id": 10,
              "position": 3,
              "class_position": 3,
              "lap_completed": 3,
              "distance_pct": 0.48,
              "last_lap_s": 98.0,
              "on_pit_road": false,
              "track_surface": 3,
              "pace_s": 98.0,
              "pace_samples": 3,
              "gap_reportable": true,
              "rival_position_fresh": true,
              "stint_laps": null,
              "stint_since": null,
              "stops": null,
              "gap_estimate_s": 2.0,
              "gap_source": "PACE_ESTIMATE",
              "direct_gap_s": null,
              "direct_gap_source": null,
              "direct_gap_difference_s": null,
              "position_source": null,
              "position_age_s": null,
              "pace_advantage_s": 2.0,
              "lap_difference": -0.02,
              "gap_evidence_valid": false,
              "gap_trend": null,
              "gap_at_line_s": null,
              "gap_start_s": null,
              "gap_change_s_per_lap": null,
              "gap_observations": 0,
              "trend_lap": null
            },
            "other_class_traffic": [],
            "traffic_status": "CURRENT",
            "traffic_reason": null,
            "speech_window_s": null,
            "speech_learned_laps": 0,
            "class_cars": [
              {
                "idx": 0,
                "name": "Synthetic 0",
                "class_id": 10,
                "position": 1,
                "class_position": 1,
                "lap_completed": 3,
                "distance_pct": 0.8,
                "last_lap_s": 99.0,
                "on_pit_road": false,
                "track_surface": 3,
                "pace_s": 99.0,
                "pace_samples": 3,
                "gap_reportable": true,
                "rival_position_fresh": true,
                "stint_laps": null,
                "stint_since": null,
                "stops": null,
                "gap_estimate_s": 30.0,
                "gap_source": "PACE_ESTIMATE",
                "direct_gap_s": null,
                "direct_gap_source": null,
                "direct_gap_difference_s": null,
                "position_source": null,
                "position_age_s": null,
                "pace_advantage_s": 1.0,
                "lap_difference": 0.3
              },
              {
                "idx": 1,
                "name": "Synthetic 1",
                "class_id": 10,
                "position": 2,
                "class_position": 2,
                "lap_completed": 3,
                "distance_pct": 0.5,
                "last_lap_s": 100.0,
                "on_pit_road": false,
                "track_surface": 3,
                "pace_s": 100.0,
                "pace_samples": 3,
                "gap_reportable": false,
                "rival_position_fresh": true,
                "stint_laps": null,
                "stint_since": null,
                "stops": null,
                "gap_estimate_s": 0.0,
                "gap_source": "PACE_ESTIMATE",
                "direct_gap_s": null,
                "direct_gap_source": null,
                "direct_gap_difference_s": null,
                "position_source": null,
                "position_age_s": null,
                "pace_advantage_s": 0.0,
                "lap_difference": 0.0
              },
              {
                "idx": 2,
                "name": "Synthetic 2",
                "class_id": 10,
                "position": 3,
                "class_position": 3,
                "lap_completed": 3,
                "distance_pct": 0.48,
                "last_lap_s": 98.0,
                "on_pit_road": false,
                "track_surface": 3,
                "pace_s": 98.0,
                "pace_samples": 3,
                "gap_reportable": true,
                "rival_position_fresh": true,
                "stint_laps": null,
                "stint_since": null,
                "stops": null,
                "gap_estimate_s": 2.0,
                "gap_source": "PACE_ESTIMATE",
                "direct_gap_s": null,
                "direct_gap_source": null,
                "direct_gap_difference_s": null,
                "position_source": null,
                "position_age_s": null,
                "pace_advantage_s": 2.0,
                "lap_difference": -0.02
              }
            ],
            "remaining_laps": 6.5,
            "finish_method": "LAP_LIMIT",
            "race_fraction": 0.35,
            "fuel_l": 9.0,
            "fuel_l_per_lap": 2.0,
            "fuel_observed_laps": 3,
            "fuel_laps": 4.5,
            "reserve_laps": 0.5,
            "fuel_to_add_l": 5.0,
            "fuel_finish_shortfall_l": 4.0,
            "fuel_reserve_l": 1.0,
            "fuel_target_l_per_lap": 1.385,
            "fuel_save_mode": "finish",
            "fuel_save_target_l_per_lap": null,
            "fuel_goal_distance_laps": 6.5,
            "fuel_goal_save_pct": 30.8,
            "fuel_save_pct": 30.8,
            "fuel_save_feasible": false,
            "tank_capacity_l": 30.0,
            "multiple_stops_needed": false,
            "stops_needed": 1,
            "fuel_run_dry": false,
            "fuel_next_stop_l": 5.0,
            "fuel_next_stop_longer_l": null,
            "finish_laps_to_go": 7,
            "finish_crossing_lap": 10,
            "finish_total_laps": null,
            "finish_may_extend": false,
            "finish_may_shorten": false,
            "finish_leader_margin_s": null,
            "finish_own_margin_s": null,
            "finish_leader_stop_s": null,
            "fuel_next_stop_full": false,
            "pit_loss_s": null,
            "rejoin_class_position_estimate": null,
            "rejoin_close": null,
            "own_stint_laps": null,
            "own_stops": null,
            "estimate_notice": "간격은 랩 진행 거리와 페이스로 환산한 추정입니다. 복귀 순위는 상대 피트·추월·교통 변화를 포함하지 않습니다.",
            "pit_transit_loss_s": null,
            "pit_stall_estimate_s": null,
            "pit_stall_range_s": null,
            "pit_loss_range_s": null,
            "pit_transit_samples": 0,
            "pit_transit_evidence": [],
            "pit_learning_rejected_reason": null,
            "pit_service_supported": true,
            "pit_service_unknown_reason": null,
            "pit_loss_auto_s": null,
            "fuel_rate_lps": null,
            "tyre_wear_pct_per_lap": null,
            "tyre_laps_on_set": null,
            "tyre_stints_on_set": null,
            "tyre_decision": "keep",
            "tyre_parts": [
              [
                "tyre_keep",
                {}
              ]
            ],
            "pit_rule": null,
            "pit_rule_source": null,
            "game": "iracing",
            "mandatory_stops_remaining": 0,
            "planned_stop_before_finish": false,
            "race_plan": {
              "run_id": "4dab90ca-717e-42e9-ae64-0878823cca31"
            },
            "pit_loss_source": null,
            "fuel_last_lap": null
          },
          "backend_version": "0.1.0",
          "engineer": "strategy",
          "report_key": "pit_soon",
          "report_delivery": "PREPARED",
          "spoken_text": "피트까지 약 다섯 랩입니다. 피트 입구를 봐 두세요.",
          "speech_source": "FIXED_CACHE",
          "media_bindings": [
            {
              "source": "prepared_default",
              "source_text": "피트까지 약 다섯 랩입니다. 피트 입구를 봐 두세요.",
              "spoken_text": "피트까지 약 다섯 랩입니다. 피트 입구를 봐 두세요.",
              "role": "strategy",
              "voice": "ko-KR-Chirp3-HD-Orus",
              "selection_binding": [
                0,
                null,
                "ko-KR-Chirp3-HD-Orus"
              ]
            }
          ]
        }
      },
      "audio_base64": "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",
      "audio_parts": null,
      "warning": "",
      "alert_categories": [
        "pitwall.pit_prepare"
      ],
      "engineer": "strategy",
      "priority": 2,
      "brief": true,
      "spoken_text": "피트까지 약 다섯 랩입니다. 피트 입구를 봐 두세요.",
      "speech_source": "FIXED_CACHE",
      "audio_mime": "audio/mpeg",
      "media_bindings": [
        {
          "source": "prepared_default",
          "source_text": "피트까지 약 다섯 랩입니다. 피트 입구를 봐 두세요.",
          "spoken_text": "피트까지 약 다섯 랩입니다. 피트 입구를 봐 두세요.",
          "role": "strategy",
          "voice": "ko-KR-Chirp3-HD-Orus",
          "selection_binding": [
            0,
            null,
            "ko-KR-Chirp3-HD-Orus"
          ]
        }
      ]
    }
  },
  "media": [
    {
      "sha256": "bee915ccbeb76b569f86df380328c5ca788e1c16c6469b4c8e9a99ca7615ac4d",
      "bytes": 15744,
      "duration_s": 3.936
    }
  ],
  "actual_key": "pit_soon",
  "canonical_event_id": null,
  "pending_current": true,
  "media_event_id": "e4ccf5a4766647668e24904ffd83c22a",
  "stale_owner_current": true,
  "stale_report": {
    "http": 200,
    "body": {
      "pit_wall": {
        "active": true,
        "session_type": "Race",
        "state": 4,
        "fuel_evidence": {
          "basis": "RECENT_OBSERVED_RANGE",
          "observed_laps": 3,
          "state": "OBSERVED",
          "consumption_range": [
            2.0,
            2.0
          ],
          "reach_range": [
            4.5,
            4.5
          ],
          "finish_margin_range": [
            -4.0,
            -4.0
          ],
          "additional_range": [
            5.0,
            5.0
          ],
          "extra_lap_additional_range": null,
          "verdict": "SHORT",
          "median": 2.0,
          "spread_pct": 0.0
        },
        "finish_state_pending": false,
        "flags": 0,
        "class_position": 2.0,
        "observed_class_position": 2.0,
        "position_status": {
          "class_position": 2.0,
          "observed_class_position": 2.0,
          "reason_code": "SCORING_PROGRESS_CHECKED",
          "progress_rank_min": 2,
          "progress_rank_max": 2,
          "unknown_cars": 0,
          "age_s": 0.0
        },
        "position_source": "SCORING_PROGRESS_CHECKED",
        "time_remaining_s": null,
        "pace_s": 100.0,
        "pace_samples": 3,
        "ahead": {
          "idx": 0,
          "name": "Synthetic 0",
          "class_id": 10,
          "position": 1,
          "class_position": 1,
          "lap_completed": 3,
          "distance_pct": 0.8,
          "last_lap_s": 99.0,
          "on_pit_road": false,
          "track_surface": 3,
          "pace_s": 99.0,
          "pace_samples": 3,
          "gap_reportable": true,
          "rival_position_fresh": true,
          "stint_laps": null,
          "stint_since": null,
          "stops": null,
          "gap_estimate_s": 30.0,
          "gap_source": "PACE_ESTIMATE",
          "direct_gap_s": null,
          "direct_gap_source": null,
          "direct_gap_difference_s": null,
          "position_source": null,
          "position_age_s": null,
          "pace_advantage_s": 1.0,
          "lap_difference": 0.3,
          "gap_evidence_valid": false,
          "gap_trend": null,
          "gap_at_line_s": null,
          "gap_start_s": null,
          "gap_change_s_per_lap": null,
          "gap_observations": 0,
          "trend_lap": null
        },
        "behind": {
          "idx": 2,
          "name": "Synthetic 2",
          "class_id": 10,
          "position": 3,
          "class_position": 3,
          "lap_completed": 3,
          "distance_pct": 0.48,
          "last_lap_s": 98.0,
          "on_pit_road": false,
          "track_surface": 3,
          "pace_s": 98.0,
          "pace_samples": 3,
          "gap_reportable": true,
          "rival_position_fresh": true,
          "stint_laps": null,
          "stint_since": null,
          "stops": null,
          "gap_estimate_s": 2.0,
          "gap_source": "PACE_ESTIMATE",
          "direct_gap_s": null,
          "direct_gap_source": null,
          "direct_gap_difference_s": null,
          "position_source": null,
          "position_age_s": null,
          "pace_advantage_s": 2.0,
          "lap_difference": -0.02,
          "gap_evidence_valid": false,
          "gap_trend": null,
          "gap_at_line_s": null,
          "gap_start_s": null,
          "gap_change_s_per_lap": null,
          "gap_observations": 0,
          "trend_lap": null
        },
        "other_class_traffic": [],
        "traffic_status": "CURRENT",
        "traffic_reason": null,
        "speech_window_s": null,
        "speech_learned_laps": 0,
        "class_cars": [
          {
            "idx": 0,
            "name": "Synthetic 0",
            "class_id": 10,
            "position": 1,
            "class_position": 1,
            "lap_completed": 3,
            "distance_pct": 0.8,
            "last_lap_s": 99.0,
            "on_pit_road": false,
            "track_surface": 3,
            "pace_s": 99.0,
            "pace_samples": 3,
            "gap_reportable": true,
            "rival_position_fresh": true,
            "stint_laps": null,
            "stint_since": null,
            "stops": null,
            "gap_estimate_s": 30.0,
            "gap_source": "PACE_ESTIMATE",
            "direct_gap_s": null,
            "direct_gap_source": null,
            "direct_gap_difference_s": null,
            "position_source": null,
            "position_age_s": null,
            "pace_advantage_s": 1.0,
            "lap_difference": 0.3
          },
          {
            "idx": 1,
            "name": "Synthetic 1",
            "class_id": 10,
            "position": 2,
            "class_position": 2,
            "lap_completed": 3,
            "distance_pct": 0.5,
            "last_lap_s": 100.0,
            "on_pit_road": false,
            "track_surface": 3,
            "pace_s": 100.0,
            "pace_samples": 3,
            "gap_reportable": false,
            "rival_position_fresh": true,
            "stint_laps": null,
            "stint_since": null,
            "stops": null,
            "gap_estimate_s": 0.0,
            "gap_source": "PACE_ESTIMATE",
            "direct_gap_s": null,
            "direct_gap_source": null,
            "direct_gap_difference_s": null,
            "position_source": null,
            "position_age_s": null,
            "pace_advantage_s": 0.0,
            "lap_difference": 0.0
          },
          {
            "idx": 2,
            "name": "Synthetic 2",
            "class_id": 10,
            "position": 3,
            "class_position": 3,
            "lap_completed": 3,
            "distance_pct": 0.48,
            "last_lap_s": 98.0,
            "on_pit_road": false,
            "track_surface": 3,
            "pace_s": 98.0,
            "pace_samples": 3,
            "gap_reportable": true,
            "rival_position_fresh": true,
            "stint_laps": null,
            "stint_since": null,
            "stops": null,
            "gap_estimate_s": 2.0,
            "gap_source": "PACE_ESTIMATE",
            "direct_gap_s": null,
            "direct_gap_source": null,
            "direct_gap_difference_s": null,
            "position_source": null,
            "position_age_s": null,
            "pace_advantage_s": 2.0,
            "lap_difference": -0.02
          }
        ],
        "remaining_laps": 6.5,
        "finish_method": "LAP_LIMIT",
        "race_fraction": 0.35,
        "fuel_l": 9.0,
        "fuel_l_per_lap": 2.0,
        "fuel_observed_laps": 3,
        "fuel_laps": 4.5,
        "reserve_laps": 0.5,
        "fuel_to_add_l": 5.0,
        "fuel_finish_shortfall_l": 4.0,
        "fuel_reserve_l": 1.0,
        "fuel_target_l_per_lap": 1.385,
        "fuel_save_mode": "finish",
        "fuel_save_target_l_per_lap": null,
        "fuel_goal_distance_laps": 6.5,
        "fuel_goal_save_pct": 30.8,
        "fuel_save_pct": 30.8,
        "fuel_save_feasible": false,
        "tank_capacity_l": 30.0,
        "multiple_stops_needed": false,
        "stops_needed": 1,
        "fuel_run_dry": false,
        "fuel_next_stop_l": 5.0,
        "fuel_next_stop_longer_l": null,
        "finish_laps_to_go": 7,
        "finish_crossing_lap": 10,
        "finish_total_laps": null,
        "finish_may_extend": false,
        "finish_may_shorten": false,
        "finish_leader_margin_s": null,
        "finish_own_margin_s": null,
        "finish_leader_stop_s": null,
        "fuel_next_stop_full": false,
        "pit_loss_s": null,
        "rejoin_class_position_estimate": null,
        "rejoin_close": null,
        "own_stint_laps": null,
        "own_stops": null,
        "estimate_notice": "간격은 랩 진행 거리와 페이스로 환산한 추정입니다. 복귀 순위는 상대 피트·추월·교통 변화를 포함하지 않습니다.",
        "pit_transit_loss_s": null,
        "pit_stall_estimate_s": null,
        "pit_stall_range_s": null,
        "pit_loss_range_s": null,
        "pit_transit_samples": 0,
        "pit_transit_evidence": [],
        "pit_learning_rejected_reason": null,
        "pit_service_supported": true,
        "pit_service_unknown_reason": null,
        "pit_loss_auto_s": null,
        "fuel_rate_lps": null,
        "tyre_wear_pct_per_lap": null,
        "tyre_laps_on_set": null,
        "tyre_stints_on_set": null,
        "tyre_decision": "keep",
        "tyre_parts": [
          [
            "tyre_keep",
            {}
          ]
        ],
        "pit_rule": null,
        "pit_rule_source": null,
        "game": "iracing",
        "mandatory_stops_remaining": 0,
        "planned_stop_before_finish": false,
        "race_plan": {
          "run_id": "4dab90ca-717e-42e9-ae64-0878823cca31"
        },
        "pit_loss_source": null,
        "fuel_last_lap": null
      },
      "report": {
        "note": {
          "id": "74f6e89e-1d58-4fd7-b728-c8f04e08ec4f",
          "created_at": 1797030029.9813979,
          "updated_at": 1797030029.9875286,
          "text": "자동 보고 · 전략 엔지니어",
          "original_text": "자동 보고 · 전략 엔지니어",
          "reply": "피트까지 약 다섯 랩입니다. 피트 입구를 봐 두세요.",
          "source": "AUTO_REPORT",
          "reply_source": "MEASURED",
          "service_error": "",
          "feelings": [],
          "context": {
            "connected": true,
            "game": "iracing",
            "identity": {
              "game": "iracing",
              "track_path": "synthetic-circuit",
              "car_path": "synthetic-gt3",
              "track_name": "Synthetic",
              "car_name": "Synthetic",
              "session_num": 0
            },
            "snapshot": {
              "session_time": 100.1,
              "session_num": 0,
              "session_state": 4,
              "session_flags": 0,
              "on_track": true,
              "is_replay": false,
              "on_pit_road": false,
              "car_left_right": 1,
              "speed_mps": 40.0,
              "brake": 0.0,
              "throttle": 0.9,
              "steering_rad": 0.0,
              "lap_number": 4,
              "lap_completed": 3,
              "distance_pct": 0.5,
              "lap_last_s": 100.0,
              "lap_best_s": 99.0,
              "class_position": 2,
              "position": 2,
              "incidents": 0,
              "engine_warnings": 0,
              "pit_service_status": 0,
              "fuel_l": 9.0,
              "rpm": null,
              "clutch": null,
              "abs_active": null,
              "tc_active": null,
              "input_sample_time_s": 100.1,
              "input_gap_s": 0.1,
              "input_fresh": true,
              "input_retransmitted": false,
              "input_held": false,
              "input_stale": false,
              "input_rewound": false,
              "input_after_gap": false,
              "speech_window_s": null,
              "workload_in_s": null,
              "brief_workload_in_s": null,
              "corner_in_s": null,
              "speech_learned_laps": 0,
              "lap_workload_in_s": null,
              "lap_preparation_ready": false,
              "speech_hold_s": 1.0,
              "fuel_l_per_lap": 2.0,
              "fuel_consumption_samples": [
                2.0,
                2.0,
                2.0
              ],
              "position_confirmed": 2.0,
              "wall_time": 1000100.1,
              "run_id": "4dab90ca-717e-42e9-ae64-0878823cca31"
            },
            "captured_at": 1000100.1,
            "pit_tire_compounds": [],
            "fuel_l_per_lap": 2.0,
            "fuel_avg_l_per_lap": 2.0,
            "fuel_observed_laps": 3,
            "fuel_feedback": [],
            "wheel_observation": {
              "supported": false,
              "available": false,
              "reason": "iRacing 타이어 값은 실시간 예열 측정으로 사용하지 않습니다.",
              "wheels": []
            },
            "corner_coach": {
              "available": false,
              "reason": "이 차량·트랙의 구간 정의가 없습니다. 주행 파일을 한 번 분석하면 다음 주행부터 구간별로 비교합니다.",
              "corner_count": 0,
              "reference_corners": 0,
              "reference_basis": "같은 실행·레이아웃·타이어 스틴트·컴파운드·노면에서 연료·온도·진입 속도가 비교 가능한 통과",
              "comparison_skipped_reason": null,
              "last_lap": null,
              "last_corner": null,
              "focus": null
            },
            "driving_learning": {
              "state": "WAITING",
              "observations": 0,
              "eligible": 0
            },
            "slip_shadow": {
              "mode": "LIVE_SHADOW",
              "run_id": null,
              "generation": 3,
              "processed_windows": 0,
              "rows": 0,
              "dropped": 0,
              "stale_results": 0,
              "failure": null,
              "producer": {},
              "safety": {},
              "latest": null,
              "live_enabled": false,
              "learning_eligible": false
            },
            "slip_question": null,
            "slip_question_scope": {
              "run_id": null,
              "game": "iracing",
              "generation": 3,
              "producer_generation": null,
              "practical_stint_id": null,
              "lap": null,
              "corner_id": null,
              "observed_at": null,
              "distance_pct": null,
              "next_corner_pct": null,
              "corner_in_progress": true
            },
            "controls": {
              "ready": false,
              "evidence_unit": "eligible_pass",
              "passes": [],
              "laps": [],
              "settings": {
                "brake_bias": null,
                "abs_setting": null,
                "tc_setting": null
              },
              "advice": [],
              "brake_s": 0,
              "abs_observed_s": 0,
              "abs_s": 0,
              "abs_duty_pct": null,
              "generation": 1
            },
            "control_recommendation": null,
            "setup_controls": {
              "ready": false,
              "advice": [],
              "capabilities": {}
            },
            "radio": {
              "briefing": "이번 트랙 레이스 브리핑입니다. 총 10랩 경기입니다. 현재 클래스 순위 표시는 2위입니다. 연료 9.0리터입니다. 출발 신호와 페이스랩 지시는 게임에서 확인하세요.",
              "capabilities": {
                "flags": true,
                "laps": true,
                "traffic": true,
                "pit_box": false,
                "pit_service": true,
                "engine": true,
                "pit_speed": false,
                "position": true,
                "briefing": true,
                "remaining": false
              },
              "pit_speed_limit_kph": null,
              "recent_laps": [],
              "history": []
            },
            "pit_wall": {
              "active": true,
              "session_type": "Race",
              "state": 4,
              "fuel_evidence": {
                "basis": "RECENT_OBSERVED_RANGE",
                "observed_laps": 3,
                "state": "OBSERVED",
                "consumption_range": [
                  2.0,
                  2.0
                ],
                "reach_range": [
                  4.5,
                  4.5
                ],
                "finish_margin_range": [
                  -4.0,
                  -4.0
                ],
                "additional_range": [
                  5.0,
                  5.0
                ],
                "extra_lap_additional_range": null,
                "verdict": "SHORT",
                "median": 2.0,
                "spread_pct": 0.0
              },
              "finish_state_pending": false,
              "flags": 0,
              "class_position": 2.0,
              "observed_class_position": 2.0,
              "position_status": {
                "class_position": 2.0,
                "observed_class_position": 2.0,
                "reason_code": "SCORING_PROGRESS_CHECKED",
                "progress_rank_min": 2,
                "progress_rank_max": 2,
                "unknown_cars": 0,
                "age_s": 0.0
              },
              "position_source": "SCORING_PROGRESS_CHECKED",
              "time_remaining_s": null,
              "pace_s": 100.0,
              "pace_samples": 3,
              "ahead": {
                "idx": 0,
                "name": "Synthetic 0",
                "class_id": 10,
                "position": 1,
                "class_position": 1,
                "lap_completed": 3,
                "distance_pct": 0.8,
                "last_lap_s": 99.0,
                "on_pit_road": false,
                "track_surface": 3,
                "pace_s": 99.0,
                "pace_samples": 3,
                "gap_reportable": true,
                "rival_position_fresh": true,
                "stint_laps": null,
                "stint_since": null,
                "stops": null,
                "gap_estimate_s": 30.0,
                "gap_source": "PACE_ESTIMATE",
                "direct_gap_s": null,
                "direct_gap_source": null,
                "direct_gap_difference_s": null,
                "position_source": null,
                "position_age_s": null,
                "pace_advantage_s": 1.0,
                "lap_difference": 0.3,
                "gap_evidence_valid": false,
                "gap_trend": null,
                "gap_at_line_s": null,
                "gap_start_s": null,
                "gap_change_s_per_lap": null,
                "gap_observations": 0,
                "trend_lap": null
              },
              "behind": {
                "idx": 2,
                "name": "Synthetic 2",
                "class_id": 10,
                "position": 3,
                "class_position": 3,
                "lap_completed": 3,
                "distance_pct": 0.48,
                "last_lap_s": 98.0,
                "on_pit_road": false,
                "track_surface": 3,
                "pace_s": 98.0,
                "pace_samples": 3,
                "gap_reportable": true,
                "rival_position_fresh": true,
                "stint_laps": null,
                "stint_since": null,
                "stops": null,
                "gap_estimate_s": 2.0,
                "gap_source": "PACE_ESTIMATE",
                "direct_gap_s": null,
                "direct_gap_source": null,
                "direct_gap_difference_s": null,
                "position_source": null,
                "position_age_s": null,
                "pace_advantage_s": 2.0,
                "lap_difference": -0.02,
                "gap_evidence_valid": false,
                "gap_trend": null,
                "gap_at_line_s": null,
                "gap_start_s": null,
                "gap_change_s_per_lap": null,
                "gap_observations": 0,
                "trend_lap": null
              },
              "other_class_traffic": [],
              "traffic_status": "CURRENT",
              "traffic_reason": null,
              "speech_window_s": null,
              "speech_learned_laps": 0,
              "class_cars": [
                {
                  "idx": 0,
                  "name": "Synthetic 0",
                  "class_id": 10,
                  "position": 1,
                  "class_position": 1,
                  "lap_completed": 3,
                  "distance_pct": 0.8,
                  "last_lap_s": 99.0,
                  "on_pit_road": false,
                  "track_surface": 3,
                  "pace_s": 99.0,
                  "pace_samples": 3,
                  "gap_reportable": true,
                  "rival_position_fresh": true,
                  "stint_laps": null,
                  "stint_since": null,
                  "stops": null,
                  "gap_estimate_s": 30.0,
                  "gap_source": "PACE_ESTIMATE",
                  "direct_gap_s": null,
                  "direct_gap_source": null,
                  "direct_gap_difference_s": null,
                  "position_source": null,
                  "position_age_s": null,
                  "pace_advantage_s": 1.0,
                  "lap_difference": 0.3
                },
                {
                  "idx": 1,
                  "name": "Synthetic 1",
                  "class_id": 10,
                  "position": 2,
                  "class_position": 2,
                  "lap_completed": 3,
                  "distance_pct": 0.5,
                  "last_lap_s": 100.0,
                  "on_pit_road": false,
                  "track_surface": 3,
                  "pace_s": 100.0,
                  "pace_samples": 3,
                  "gap_reportable": false,
                  "rival_position_fresh": true,
                  "stint_laps": null,
                  "stint_since": null,
                  "stops": null,
                  "gap_estimate_s": 0.0,
                  "gap_source": "PACE_ESTIMATE",
                  "direct_gap_s": null,
                  "direct_gap_source": null,
                  "direct_gap_difference_s": null,
                  "position_source": null,
                  "position_age_s": null,
                  "pace_advantage_s": 0.0,
                  "lap_difference": 0.0
                },
                {
                  "idx": 2,
                  "name": "Synthetic 2",
                  "class_id": 10,
                  "position": 3,
                  "class_position": 3,
                  "lap_completed": 3,
                  "distance_pct": 0.48,
                  "last_lap_s": 98.0,
                  "on_pit_road": false,
                  "track_surface": 3,
                  "pace_s": 98.0,
                  "pace_samples": 3,
                  "gap_reportable": true,
                  "rival_position_fresh": true,
                  "stint_laps": null,
                  "stint_since": null,
                  "stops": null,
                  "gap_estimate_s": 2.0,
                  "gap_source": "PACE_ESTIMATE",
                  "direct_gap_s": null,
                  "direct_gap_source": null,
                  "direct_gap_difference_s": null,
                  "position_source": null,
                  "position_age_s": null,
                  "pace_advantage_s": 2.0,
                  "lap_difference": -0.02
                }
              ],
              "remaining_laps": 6.5,
              "finish_method": "LAP_LIMIT",
              "race_fraction": 0.35,
              "fuel_l": 9.0,
              "fuel_l_per_lap": 2.0,
              "fuel_observed_laps": 3,
              "fuel_laps": 4.5,
              "reserve_laps": 0.5,
              "fuel_to_add_l": 5.0,
              "fuel_finish_shortfall_l": 4.0,
              "fuel_reserve_l": 1.0,
              "fuel_target_l_per_lap": 1.385,
              "fuel_save_mode": "finish",
              "fuel_save_target_l_per_lap": null,
              "fuel_goal_distance_laps": 6.5,
              "fuel_goal_save_pct": 30.8,
              "fuel_save_pct": 30.8,
              "fuel_save_feasible": false,
              "tank_capacity_l": 30.0,
              "multiple_stops_needed": false,
              "stops_needed": 1,
              "fuel_run_dry": false,
              "fuel_next_stop_l": 5.0,
              "fuel_next_stop_longer_l": null,
              "finish_laps_to_go": 7,
              "finish_crossing_lap": 10,
              "finish_total_laps": null,
              "finish_may_extend": false,
              "finish_may_shorten": false,
              "finish_leader_margin_s": null,
              "finish_own_margin_s": null,
              "finish_leader_stop_s": null,
              "fuel_next_stop_full": false,
              "pit_loss_s": null,
              "rejoin_class_position_estimate": null,
              "rejoin_close": null,
              "own_stint_laps": null,
              "own_stops": null,
              "estimate_notice": "간격은 랩 진행 거리와 페이스로 환산한 추정입니다. 복귀 순위는 상대 피트·추월·교통 변화를 포함하지 않습니다.",
              "pit_transit_loss_s": null,
              "pit_stall_estimate_s": null,
              "pit_stall_range_s": null,
              "pit_loss_range_s": null,
              "pit_transit_samples": 0,
              "pit_transit_evidence": [],
              "pit_learning_rejected_reason": null,
              "pit_service_supported": true,
              "pit_service_unknown_reason": null,
              "pit_loss_auto_s": null,
              "fuel_rate_lps": null,
              "tyre_wear_pct_per_lap": null,
              "tyre_laps_on_set": null,
              "tyre_stints_on_set": null,
              "tyre_decision": "keep",
              "tyre_parts": [
                [
                  "tyre_keep",
                  {}
                ]
              ],
              "pit_rule": null,
              "pit_rule_source": null,
              "game": "iracing",
              "mandatory_stops_remaining": 0,
              "planned_stop_before_finish": false,
              "race_plan": {
                "run_id": "4dab90ca-717e-42e9-ae64-0878823cca31"
              },
              "pit_loss_source": null,
              "fuel_last_lap": null
            },
            "backend_version": "0.1.0",
            "engineer": "strategy",
            "report_key": "pit_soon",
            "report_delivery": "PREPARED",
            "spoken_text": "피트까지 약 다섯 랩입니다. 피트 입구를 봐 두세요.",
            "speech_source": "FIXED_CACHE",
            "media_bindings": [
              {
                "source": "prepared_default",
                "source_text": "피트까지 약 다섯 랩입니다. 피트 입구를 봐 두세요.",
                "spoken_text": "피트까지 약 다섯 랩입니다. 피트 입구를 봐 두세요.",
                "role": "strategy",
                "voice": "ko-KR-Chirp3-HD-Orus",
                "selection_binding": [
                  0,
                  null,
                  "ko-KR-Chirp3-HD-Orus"
                ]
              }
            ]
          }
        },
        "audio_base64": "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",
        "audio_parts": null,
        "warning": "",
        "alert_categories": [
          "pitwall.pit_prepare"
        ],
        "engineer": "strategy",
        "priority": 2,
        "brief": true,
        "spoken_text": "피트까지 약 다섯 랩입니다. 피트 입구를 봐 두세요.",
        "speech_source": "FIXED_CACHE",
        "audio_mime": "audio/mpeg",
        "media_bindings": [
          {
            "source": "prepared_default",
            "source_text": "피트까지 약 다섯 랩입니다. 피트 입구를 봐 두세요.",
            "spoken_text": "피트까지 약 다섯 랩입니다. 피트 입구를 봐 두세요.",
            "role": "strategy",
            "voice": "ko-KR-Chirp3-HD-Orus",
            "selection_binding": [
              0,
              null,
              "ko-KR-Chirp3-HD-Orus"
            ]
          }
        ]
      }
    }
  },
  "eligible_prepared": true
}
;
const crypto = require('crypto');
const sha = raw => crypto.createHash('sha256').update(raw).digest('hex');
const clone = value => JSON.parse(JSON.stringify(value));
const selectedHash = 'bee915ccbeb76b569f86df380328c5ca788e1c16c6469b4c8e9a99ca7615ac4d';
const results = [];
let host, view, players, sockets, trace, plans, requests, game, run, connected, quiet, workload;
let holdSelection, selectionRelease, holdSink, sinkReleases, holdEffect, effectReleases, holdNative, nativeReleases;
let manualEnd, failedStarts, heldAck, ackRelease, effectSpy;
jest.mock('./SessionLogAutoSend', () => ({ useSessionLogAuto: () => ({ state: { enabled: true, available: true } }) }));
jest.mock('../lib/voiceLibrary', () => ({ ...jest.requireActual('../lib/voiceLibrary'), __esModule: true,
  default: () => ({ revision: 0, removalRevision: 0 }) }));
jest.mock('../voiceAudio', () => ({ ...jest.requireActual('../voiceAudio'), VoiceRecorder: class { async prepare() {} close() {} } }));
const response = body => ({ ok: true, status: 200, json: async () => body });
const flush = () => act(async () => { for (let i = 0; i < 45; i++) await Promise.resolve(); });
const page = selected => <GameContext.Provider value={{ selectedGame: selected, activeGame: selected }}>
  <LiveCoach apiBase="http://inert" monitor visible={false}>{value => { host = value; return null; }}</LiveCoach>
</GameContext.Provider>;
const currentPlayers = () => players.filter(p => p.hash === selectedHash);
const accepted = () => trace.filter(t => t.event === 'native_start' && t.hash === selectedHash);
const acknowledgements = () => trace.filter(t => t.url?.endsWith('/ack'));
const diagnostics = () => trace.filter(t => t.url?.endsWith('/radio-delivery')).flatMap(t => t.body.events)
  .filter(event => event.key === registered.actual_key);
const observe = control => ({ control, starts: accepted(), ack: acknowledgements(), feedback: diagnostics(), error: host.error,
  report_requests: trace.filter(t => t.url?.endsWith('/reports')), selected_native_requests: trace.filter(t => t.event === 'native_request' && t.hash === selectedHash),
  notes: host.notes.map(n => ({ id: n.id, reply: n.reply })) });
const freshBody = (id = registered.body.report.note.id, multipart = false, notice = false) => {
  const body = clone(registered.body);
  body.report.note.id = id; body.report.note.context.snapshot.run_id = run;
  if (multipart) {
    body.report.audio_parts = [body.report.audio_base64, body.report.audio_base64];
    body.report.spoken_text = `${body.report.spoken_text} ${body.report.spoken_text}`;
  }
  if (notice) body.report.class_notice = { side: 'behind', cars: [101] };
  return body;
};
function queue(mode = 'held', body = freshBody()) {
  const plan = { mode, body }; plans.push(plan); return plan;
}
async function feed() {
  const socket = sockets.filter(s => s.url.includes('/spotter/events') && !s.closed).at(-1);
  if (!socket?.onmessage) return;
  const wire = clone(registered.current_wire);
  Object.assign(wire, { sent_at: Date.now() / 1000, game, run_id: run });
  Object.assign(wire.radio, { events: [], run_id: run, connected, quiet, brief_quiet: quiet, workload_in_s: workload });
  await act(async () => socket.onmessage({ data: JSON.stringify(wire) }));
}
async function pump(ms) {
  for (let i = 0; i < Math.ceil(ms / 100); i++) { await feed(); await act(async () => jest.advanceTimersByTime(100)); await flush(); }
}
async function setup() {
  view = render(page(game)); await flush();
  await act(async () => host.changeWallPreferences(registered.request)); await flush();
  await act(async () => host.toggleWall()); await flush(); await feed(); await flush();
  expect(host.spotter.voiceSelectionReady).toBe(true);
}
async function issue(mode = 'held', body = freshBody()) {
  const plan = queue(mode, body); await pump(2100); expect(requests).toContain(plan); return plan;
}
async function release(plan) { await act(async () => plan.release()); await flush(); }
async function changePack(role = 'strategy') {
  const voice = { spotter: 'fenrir', coach: 'algenib', race: 'charon', strategy: 'orus' }[role];
  const key = `standard-short-${role}-${voice}@2.5.0`;
  await act(async () => host.spotter.changeSettings({ voice_packs: { ...host.spotter.settings.voice_packs, [role]: key } }));
  await flush(); expect(host.spotter.voiceSelectionReady).toBe(true); expect(host.spotter.settings.voice_packs[role]).toBe(key);
}
async function changeVoice() {
  await act(async () => host.spotter.changeSettings({ voice: 'Aoede' })); await flush();
  expect(host.spotter.voiceSelectionReady).toBe(true);
}
async function confirmNewGeneration() {
  const prior = host.spotter.selectionSync.generation;
  await act(async () => host.spotter.retrySelection()); await flush();
  expect(host.spotter.selectionSync.generation).toBeGreaterThan(prior);
}
async function beginPendingSelection() {
  holdSelection = true; act(() => { host.spotter.changeSettings({ voice: 'Aoede' }); }); await flush();
  expect(host.spotter.voiceSelectionReady).toBe(false);
}
async function releaseMediaWait(control) {
  const pending = holdSink ? sinkReleases : holdEffect ? effectReleases : nativeReleases;
  expect(pending.length).toBeGreaterThan(0); expect(accepted()).toHaveLength(0);
  if (control.endsWith('pack')) await changePack();
  holdSink = false; holdEffect = false; holdNative = false;
  await act(async () => { for (const value of pending) typeof value === 'function' ? value() : value.resolve(); }); await flush();
}
async function freshRecovery() {
  game = registered.game; run = registered.body.report.note.context.snapshot.run_id; connected = true; quiet = true; workload = null;
  view.rerender(page(game)); await flush(); act(() => host.audioOutput.setPriorityGate(false));
  if (host.audioOutput.muted) { await act(async () => host.audioOutput.toggleMute()); await flush(); }
  await act(async () => host.spotter.changeSettings({ voice: 'Fenrir', voice_packs: {} })); await flush(); await pump(1300);
  const prior = accepted().length, ackCount = acknowledgements().length;
  await issue('current'); await pump(6000);
  expect(accepted().slice(prior)).toHaveLength(1); expect(acknowledgements().slice(ackCount)).toHaveLength(1);
}
async function changeDuringSecondSink() {
  holdSink = true; await pump(3100); expect(sinkReleases.length).toBeGreaterThan(0);
  await changePack(); holdSink = false; await act(async () => sinkReleases.forEach(done => done())); await flush();
}
beforeEach(() => {
  jest.useFakeTimers(); jest.setSystemTime(1000100100); localStorage.clear();
  players = []; sockets = []; trace = []; plans = []; requests = []; game = registered.game;
  run = registered.body.report.note.context.snapshot.run_id; connected = true; quiet = true; workload = null;
  holdSelection = false; selectionRelease = null; holdSink = false; sinkReleases = []; holdEffect = false; effectReleases = [];
  holdNative = false; nativeReleases = []; manualEnd = false; failedStarts = 0; heldAck = false; ackRelease = null;
  const warm = radioEffect.warm;
  effectSpy = jest.spyOn(radioEffect, 'warm').mockImplementation((...args) => holdEffect
    ? new Promise(resolve => effectReleases.push(resolve)) : warm(...args));
  Object.defineProperty(navigator, 'locks', { configurable: true, value: undefined });
  Object.defineProperty(navigator, 'mediaDevices', { configurable: true, value: { enumerateDevices: async () => [], addEventListener() {}, removeEventListener() {},
    getUserMedia: jest.fn(() => { throw Error('No microphone in owned report fixture'); }) } });
  Object.defineProperty(HTMLMediaElement.prototype, 'setSinkId', { configurable: true, value: jest.fn(async () => {}) });
  global.WebSocket = jest.fn(url => { const s = { url: String(url), send: jest.fn(), close: jest.fn(() => { s.closed = true; }) }; sockets.push(s); return s; });
  global.Audio = jest.fn(src => {
    const raw = Buffer.from(src.split(',').at(-1), 'base64'), hash = sha(raw);
    const p = { src, hash, currentTime: 0, duration: hash === selectedHash ? 3.936 : .03, readyState: 4, paused: true,
      load: jest.fn(), addEventListener: jest.fn(), removeAttribute: jest.fn(), pause: jest.fn(() => { p.paused = true; }),
      setSinkId: jest.fn(() => holdSink ? new Promise(resolve => sinkReleases.push(resolve)) : Promise.resolve()) };
    const begin = () => {
      if (p.paused) return;
      p.onplaying?.();
      if (p._heard && !p.paused) trace.push({ event: 'native_start', hash, rate: p.playbackRate, pitch: p.preservesPitch, at: Date.now() });
      if (!manualEnd && !p.paused) setTimeout(() => { p.currentTime = p.duration; p.ended = true; p.onended?.(); }, p.duration / (p.playbackRate || 1) * 1000);
    };
    p.play = jest.fn(() => {
      trace.push({ event: 'native_request', hash, at: Date.now() }); p.paused = false;
      if (hash === selectedHash && failedStarts > 0) { failedStarts -= 1; return Promise.reject(new Error('CONTROLLED_REPORT_START_FAILURE')); }
      if (holdNative) return new Promise((resolve, reject) => nativeReleases.push({ resolve: () => { begin(); resolve(); }, reject }));
      begin(); return Promise.resolve();
    });
    players.push(p); return p;
  });
  global.fetch = jest.fn(async (url, options = {}) => {
    url = String(url); const body = options.body ? JSON.parse(options.body) : null; trace.push({ url, body, at: Date.now() });
    if (url.endsWith('/status')) return response({ connected, game, snapshot: { ...registered.body.report.note.context.snapshot,
      run_id: run, quiet, workload_in_s: workload }, speech: {} });
    if (url.endsWith('/reports')) {
      const plan = plans[0];
      if (!plan || body.deferred_report_ids?.includes(String(plan.body.report.note.id))) return response({ pit_wall: registered.body.pit_wall, report: null });
      plans.shift(); requests.push(plan);
      if (plan.mode === 'held') return new Promise((resolve, reject) => { plan.release = () => resolve(response(plan.body)); plan.reject = reject; });
      if (plan.mode === 'decode') return { ok: true, json: () => new Promise(resolve => { plan.release = () => resolve(plan.body); }) };
      return response(plan.body);
    }
    if (url.endsWith('/ack')) {
      if (heldAck) return new Promise(resolve => { ackRelease = () => resolve(response({ accepted: true, note: { ...registered.body.report.note, reply: 'STALE ACK REPLY' } })); });
      const id = url.split('/').at(-2); return response({ accepted: true, note: { ...registered.body.report.note, id, context: { ...registered.body.report.note.context, snapshot: { ...registered.body.report.note.context.snapshot, run_id: run } } } });
    }
    if (url.endsWith('/spotter/settings') || url.endsWith('/spotter/prepare')) {
      const ready = () => response(url.endsWith('/prepare') ? { clips: { test: { audio_base64: 'inert-test-only' } }, state: 'READY' } : {});
      if (holdSelection) return new Promise(resolve => { selectionRelease = () => resolve(ready()); });
      return ready();
    }
    if (url.endsWith('/radio-delivery')) return response({ accepted: body.events.length });
    if (url.endsWith('/notes')) return response({ notes: [] });
    if (url.endsWith('/speech-shortcuts')) return response({ bindings: {} });
    return response({});
  });
});
afterEach(() => { view?.unmount(); effectSpy.mockRestore(); jest.useRealTimers(); });
afterAll(() => console.info('REPORT_OWNERSHIP_OBSERVATIONS ' + JSON.stringify({ source: registered.source_sha256,
  evidence: registered.evidence, media: registered.media, results })));

test.each(['current', 'pack', 'pack-spotter', 'pack-coach', 'pack-race', 'voice', 'generation', 'selection-pending', 'pack-ABA', 'game', 'game-ABA', 'run', 'run-ABA', 'disconnect', 'unmount',
  'decode-current', 'decode-pack', 'sink-current', 'sink-pack', 'effect-current', 'effect-pack', 'native-current', 'native-pack',
  'mute-after-issue', 'mute-ABA', 'priority', 'priority-pack', 'window-expiry'])
('original registered report owns every delayed continuation: %s', async control => {
  await setup();
  if (control === 'window-expiry') { await act(async () => host.changeWallPreferences({ hold_enabled: true })); await flush(); }
  expect(sha(Buffer.from(registered.body.report.audio_base64.split(',').at(-1), 'base64'))).toBe(selectedHash);
  const plan = await issue(control.startsWith('decode') ? 'decode' : 'held');
  if (['pack', 'decode-pack', 'priority-pack'].includes(control)) await changePack();
  if (['pack-spotter', 'pack-coach', 'pack-race'].includes(control)) await changePack(control.slice(5));
  if (control === 'voice') await changeVoice();
  if (control === 'generation') await confirmNewGeneration();
  if (control === 'selection-pending') await beginPendingSelection();
  if (control === 'pack-ABA') { await changePack(); await act(async () => host.spotter.changeSettings({ voice_packs: {} })); await flush(); }
  if (control === 'game' || control === 'game-ABA') { game = 'lmu'; view.rerender(page(game)); await flush(); if (control === 'game-ABA') { game = registered.game; view.rerender(page(game)); await flush(); } }
  if (control === 'run' || control === 'run-ABA') { run = 'synthetic-replacement-run'; await feed(); await pump(1300);
    if (control === 'run-ABA') { run = registered.body.report.note.context.snapshot.run_id; await feed(); await pump(1300); } }
  if (control === 'disconnect') { connected = false; await feed(); await pump(1300); }
  if (control === 'unmount') view.unmount();
  if (control === 'mute-after-issue' || control === 'mute-ABA') { await act(async () => host.audioOutput.toggleMute()); await flush(); if (control === 'mute-ABA') { await act(async () => host.audioOutput.toggleMute()); await flush(); } }
  if (control.startsWith('priority')) act(() => host.audioOutput.setPriorityGate(true));
  if (control === 'window-expiry') { workload = 0; quiet = false; await feed(); await pump(1300); }
  holdSink = control.startsWith('sink'); holdEffect = control.startsWith('effect'); holdNative = control.startsWith('native');
  await release(plan);
  if (holdSink || holdEffect || holdNative) await releaseMediaWait(control);
  if (control === 'selection-pending') { holdSelection = false; await act(async () => selectionRelease()); await flush(); }
  if (control !== 'unmount') await pump(6000);
  const positive = ['current', 'decode-current', 'sink-current', 'effect-current', 'native-current'].includes(control);
  const starts = accepted(), acks = acknowledgements(), feedback = diagnostics();
  results.push(observe(control));
  expect(starts).toHaveLength(positive ? 1 : 0); expect(acks).toHaveLength(positive ? 1 : 0);
  expect(starts.every(s => s.hash === selectedHash && s.rate === 1.15 && s.pitch)).toBe(true);
  expect(feedback.filter(d => d.status === 'completed')).toHaveLength(positive ? 1 : 0);
  if (!positive && control !== 'unmount') await freshRecovery();
});

test.each(['current', 'mid-pack', 'second-sink-pack', 'mid-workload'])('multipart keeps original owner and absolute rate: %s', async control => {
  await setup(); const plan = await issue('held', freshBody(undefined, true));
  await release(plan); expect(accepted()).toHaveLength(1);
  if (control === 'second-sink-pack') await changeDuringSecondSink();
  if (control === 'mid-pack') await changePack();
  if (control === 'mid-workload') { workload = 0; quiet = false; await feed(); await flush(); }
  await pump(9000);
  const current = control === 'current' || control === 'mid-workload';
  expect(accepted()).toHaveLength(current ? 2 : 1); expect(acknowledgements()).toHaveLength(current ? 1 : 0);
  expect(accepted().every(s => s.rate === 1.3 && s.pitch)).toBe(true);
  const events = diagnostics(), first = events.find(e => e.status === 'started');
  expect(first).toBeDefined(); expect(events.every(e => e.event_id === first.event_id && e.run_id === first.run_id && e.text === first.text)).toBe(true);
  results.push(observe('multipart-' + control));
});

test('revoked late completion cannot consume a class notice or acknowledge; fresh same notice succeeds', async () => {
  await setup(); manualEnd = true; const plan = await issue('held', freshBody(undefined, false, true));
  await release(plan); expect(accepted()).toHaveLength(1); const old = currentPlayers().at(-1);
  await changePack();
  await act(async () => { old.currentTime = old.duration; old.ended = true; old.onended?.(); }); await flush();
  expect(acknowledgements()).toHaveLength(0);
  manualEnd = false; await issue('current', freshBody(undefined, false, true)); await pump(6000);
  expect(accepted()).toHaveLength(2); expect(acknowledgements()).toHaveLength(1);
  const events = diagnostics(); expect(events.every(e => e.event_id === String(registered.body.report.note.id))).toBe(true);
  results.push(observe('late-completion-class'));
});

test('an ACK issued while current cannot publish its late note into a new selection', async () => {
  await setup(); heldAck = true; await issue('current'); await pump(6000);
  expect(acknowledgements()).toHaveLength(1); expect(ackRelease).toEqual(expect.any(Function));
  await changePack(); await act(async () => ackRelease()); await flush();
  expect(host.notes.some(n => n.reply === 'STALE ACK REPLY')).toBe(false);
  results.push(observe('late-ack-publication'));
});

test.each(['mute', 'speak-off', 'muted-pending-selection', 'audio-unavailable-pending-selection'])('current text-only reports do not require voice readiness: %s', async control => {
  await setup();
  if (control === 'speak-off') act(() => host.setWallSpeak(false));
  else if (control !== 'audio-unavailable-pending-selection') await act(async () => host.audioOutput.toggleMute());
  await flush();
  if (control.endsWith('pending-selection')) await beginPendingSelection();
  const body = freshBody();
  if (control === 'audio-unavailable-pending-selection') { delete body.report.audio_base64; body.report.audio_parts = []; }
  await issue('current', body); await pump(3000);
  expect(accepted()).toHaveLength(0); expect(acknowledgements()).toHaveLength(1);
  expect(acknowledgements()[0].body.audio_completed).toBe(false);
  expect(host.notes.some(n => String(n.id) === String(registered.body.report.note.id))).toBe(true);
  results.push(observe('text-only-' + control));
  if (selectionRelease) { holdSelection = false; await act(async () => selectionRelease()); await flush(); }
});

test('actual standby host does not consume a report; takeover owns a fresh current request', async () => {
  let acquire;
  Object.defineProperty(navigator, 'locks', { configurable: true, value: { request: (_name, callback) => {
    acquire = callback; return new Promise(() => {});
  } } });
  await setup(); expect(host.audioOutput.standby).toBe(true);
  const plan = queue('current'); await pump(2100); expect(requests).not.toContain(plan);
  expect(accepted()).toHaveLength(0); expect(acknowledgements()).toHaveLength(0);
  act(() => { acquire(); }); await flush(); expect(host.audioOutput.standby).toBe(false);
  await pump(7000); expect(requests).toContain(plan); expect(accepted()).toHaveLength(1); expect(acknowledgements()).toHaveLength(1);
  results.push(observe('standby-takeover'));
});

test('stale report request errors cannot overwrite current error or defer its fresh retry', async () => {
  await setup(); const plan = await issue(); await changePack(); const prior = host.error;
  await act(async () => plan.reject(new Error('STALE_REPORT_FAILURE'))); await flush(); expect(host.error).toBe(prior);
  await issue('current'); await pump(6000); expect(accepted()).toHaveLength(1); expect(acknowledgements()).toHaveLength(1);
  results.push(observe('stale-error-fresh-retry'));
});

test('current failed start retains existing backoff and a completed retry acknowledges once', async () => {
  await setup(); failedStarts = 1; await issue('current'); await flush();
  expect(acknowledgements()).toHaveLength(0);
  queue('current'); await pump(2000); expect(currentPlayers().filter(p => p.play.mock.calls.length)).toHaveLength(1);
  await pump(10000); expect(accepted()).toHaveLength(1); expect(acknowledgements()).toHaveLength(1);
  expect(diagnostics().some(e => e.status === 'failed')).toBe(true);
  results.push(observe('current-failed-start-backoff'));
});

test('automatic report resume budget follows the note when its spoken text changes', async () => {
  await setup();
  const bodies = [0, 1, 2, 3].map(index => {
    const body = freshBody();
    body.report.spoken_text = `${body.report.spoken_text} variant-${index}`;
    return body;
  });
  await issue('current', bodies.shift());
  expect(accepted()).toHaveLength(1);
  for (let attempt = 0; attempt < 3; attempt += 1) {
    await act(async () => host.audioOutput.stop('nearby_car'));
    await flush();
    queue('current', bodies[attempt]);
    await pump(2200);
  }
  expect(accepted()).toHaveLength(1 + 2);
  expect(acknowledgements()).toHaveLength(0);
  expect(diagnostics().filter(event => event.status === 'interrupted')).toHaveLength(3);
  results.push(observe('automatic-report-resume-budget'));
});

test('missing current run cannot authorize audio or ACK; a known-run fresh request succeeds', async () => {
  await setup(); const body = freshBody();
  const plan = queue('held', body);
  run = null; await pump(2300); expect(requests).toContain(plan);
  await release(plan); await pump(3000);
  expect(accepted()).toHaveLength(0); expect(acknowledgements()).toHaveLength(0);
  results.push(observe('missing-current-run-refusal'));
  run = registered.body.report.note.context.snapshot.run_id; await pump(1300);
  const recovery = queue('current'); await pump(9000); expect(requests).toContain(recovery);
  expect(accepted()).toHaveLength(1); expect(acknowledgements()).toHaveLength(1);
});
