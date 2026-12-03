export interface Person {
  id: string;
  name: string;
  role: 'dm' | 'player' | 'guest';
  character_name: string;
  color: string;
  aliases: string[];
}

export interface VocabEntry { term: string; category: string; source: string }

export interface Condition { name: string; rounds: number | null; note?: string; source?: string }

export interface Action { name: string; desc: string; recharge?: number; per_day?: number; cost?: number; attack_bonus?: number }

export interface StatBlock {
  key: string; name: string; size?: string; type?: string; alignment?: string; ac: number; ac_note?: string; hp: number;
  hit_dice?: string; speed?: string; abilities?: Record<string, number>; saves?: Record<string, number>;
  skills?: Record<string, number>; senses?: string; languages?: string; resistances: string[]; vulnerabilities: string[];
  immunities: string[]; condition_immunities: string[]; cr: number | string; xp: number; traits: Action[]; actions: Action[];
  bonus_actions: Action[]; reactions: Action[]; legendary_actions: Action[]; legendary_per_round: number;
  legendary_resistance: number; source?: string; custom?: boolean;
}

export interface Character {
  id: string; name: string; player: string | null; race: string; classes: { name: string; level: number; subclass?: string }[];
  level: number; max_hp: number; ac: number; speed: string; abilities: Record<string, number>; saves: Record<string, number>;
  skills: Record<string, number>; passive_perception: number; init_bonus: number; prof_bonus: number;
  spell_slots: Record<string, number>; pact_magic: boolean; spell_save_dc: number | null; spells: string[];
  resources: Record<string, { max: number; recharge: 'short' | 'long' }>; resistances: string[]; immunities: string[];
  vulnerabilities: string[]; features: string[]; senses: string; notes: string; source: string;
}

export interface PCState {
  hp: number; max_hp: number; temp_hp: number; conditions: Condition[]; exhaustion: number;
  slots_used: Record<string, number>; resources_used: Record<string, number>; inspiration: boolean;
  concentration: { spell: string } | null; death_saves: { success: number; failure: number }; stable: boolean; dead: boolean;
}

export interface Combatant {
  id: string; kind: 'pc' | 'monster'; name: string; base?: string; initiative: number | null; init_bonus: number;
  reaction_used: boolean; hp?: number; max_hp?: number; temp_hp?: number; ac?: number; conditions?: Condition[];
  concentration?: { spell: string } | null; statblock?: StatBlock; legendary_used?: number; lr_used?: number;
  recharge?: Record<string, boolean>; defeated?: boolean; notes?: string; group?: string | null;
}

export interface Prompt { id: string; kind: string; text: string; target: string | null; data: Record<string, any> }

export interface Suggestion {
  id: string; tool: string; params: Record<string, any>; preview: string; reason: string; confidence: number;
  line_ids: number[]; options: { label: string; params: Record<string, any>; preview: string }[]; ts?: string;
  scene?: SceneBrief;
}

/** A place in the adventure, as offered when someone at the table says they want to go there. */
export interface SceneBrief {
  id: number; title?: string; page?: number; read_aloud?: string; summary?: string; encounter?: boolean;
  monsters?: { name: string; count: number }[]; flags?: string[]; visited?: boolean;
}

export interface Card {
  id: string; kind: 'rule' | 'spell' | 'condition' | 'npc' | 'nudge'; title: string; body: string; source: string; line_id: number | null;
  version_note: string; key: string; extra: { name: string; kind: string; key: string }[]; ts: number;
}

export interface SrdHit { kind: string; key: string; name: string; text: string; version: string; data: any; source: string; version_note: string }

export interface GameState {
  campaign: { name: string; rules_version: '2014' | '2024' };
  characters: Record<string, Character>;
  party: Record<string, PCState>;
  combat: { active: boolean; round: number; current: string | null; combatants: Record<string, Combatant>; group_initiative: boolean };
  prompts: Record<string, Prompt>;
  suggestions: Record<string, Suggestion>;
  location: string;
  bestiary: Record<string, StatBlock>;
  world: Record<string, any>;
  quests: Record<string, any>;
  threads: Record<string, any>;
  ledger: any[];
  maps: Record<string, { pins: Record<string, any>; grid: { on: boolean; size: number; dx?: number; dy?: number; feet?: number };
    party: { x: number; y: number } | null; image: string | null; title?: string }>;
  adventure: { active: number | null; scene: number | null; scene_title: string; visited: number[]; edits: Record<string, any> };
  people: Record<string, Person>;
  vocab: Record<string, VocabEntry>;
  replacements: Record<string, string>;
  line_edits: Record<string, { text?: string; person_id?: string | null }>;
  diar_map: Record<string, string>;
  notes: { id: string; text: string; kind: string; ts: string }[];
  player_screen?: { map: string | null; follow: boolean; blank: boolean };
}

export interface Line {
  id: number;
  ts: string;
  t_start: number;
  t_end: number;
  channel: string;
  epoch: number;
  diar_label: number | null;
  auto_person_id: string | null;
  speaker_id: string | null;
  speaker_source: string;
  speaker_conf: number | null;
  speaker_edited: boolean;
  text: string;
  raw_text: string;
  edited: boolean;
  confidence: number | null;
  provider: string;
}

export interface ActionGroup {
  group_id: string;
  ts: string;
  actor: 'dm' | 'auto' | 'command' | 'system';
  tool: string;
  summaries: string[];
  undoable: boolean;
  is_undo: boolean;
  undone: boolean;
  status: string;
  source_line_ids: number[];
}

export interface ChannelStatus {
  gate?: number; peak?: number; speech_s?: number; lines?: number;
  id: string;
  label: string;
  kind: 'room' | 'phone';
  person_id: string | null;
  status: 'idle' | 'connecting' | 'live' | 'retrying' | 'unavailable' | 'paused';
  error: string;
  level: number;
  backlog_s: number;
  dropped_s: number;
  clients: number;
}

export interface Status {
  phones_seen?: Record<string, number>;   // person id -> seconds since their phone last opened the mic page
  listening: boolean;
  pause_reason: string;
  stt_provider: string;
  stt_label: string;
  stt_ready: boolean;
  llm_ready: boolean;
  channels: ChannelStatus[];
  cost: { session_usd: number; cap_usd: number };
  voice: { available: boolean; reason: string; counts: Record<string, number> };
  phone_enabled: boolean;
  listener: { mode: string; llm: boolean; last_used: string; last_error: string; pending: number };
}

export type Settings = Record<string, any>;

export interface SessionInfo { id: number; number: number; title: string; started_at: string; ended_at: string | null }

export interface Notice { id: number; level: 'info' | 'warn' | 'error'; text: string; groups?: string[]; ts: number }

export interface Bootstrap {
  campaign_id: number;
  session: SessionInfo;
  state: GameState;
  lines: Line[];
  actions: ActionGroup[];
  settings: Settings;
  status: Status;
  providers: Record<string, { label: string; cloud: boolean; destination: string }>;
  cards: Card[];
}
