export interface Person {
  id: string;
  name: string;
  role: 'dm' | 'player' | 'guest';
  character_name: string;
  color: string;
  aliases: string[];
}

export interface VocabEntry { term: string; category: string; source: string }

export interface GameState {
  campaign: { name: string; rules_version: '2014' | '2024' };
  people: Record<string, Person>;
  vocab: Record<string, VocabEntry>;
  replacements: Record<string, string>;
  line_edits: Record<string, { text?: string; person_id?: string | null }>;
  diar_map: Record<string, string>;
  notes: { id: string; text: string; kind: string; ts: string }[];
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
}
