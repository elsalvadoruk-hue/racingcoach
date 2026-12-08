// Only source-validated safety calls get this independent interruption rank.
// Ordinary priority-2 reports keep their existing arbitration with replies.
const OVERLAP = new Set(['left', 'right', 'both', 'two_left', 'two_right', 'left_only', 'right_only',
  'left_one', 'right_one', 'clear_left', 'clear_right', 'clear_all', 'hold', 'hold_left', 'hold_right',
  'hold_both', 'hold_two_left', 'hold_two_right']);
const RANKS = Object.freeze({ hazard: 1, caution: 2, red: 3, overlap: 4 });

export function safetyAudioClass(event) {
  if (OVERLAP.has(event.key)) return 'overlap';
  if (event.priority < 2) return undefined;
  if (event.key === 'red') return 'red';
  if (event.key === 'caution') return 'caution';
  if (['yellow', 'debris', 'hazard_slow_ahead', 'hazard_off_ahead'].includes(event.key)) return 'hazard';
  return undefined;
}

export const safetyAudioRank = safety => Object.hasOwn(RANKS, safety) ? RANKS[safety] : 0;
