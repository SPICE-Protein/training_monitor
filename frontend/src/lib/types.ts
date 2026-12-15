export type User = {
	id: string;
	email: string;
	name: string;
	is_admin: 0 | 1 | boolean;
	last_login_at?: number | null;
};

export type Org = { id: string; slug: string; name: string; created_at: number; members?: number };

export type Project = {
	id: string;
	org_id: string;
	slug: string;
	name: string;
	description: string;
	kind: string;
	config: ProjectConfig;
	flow_id?: string | null;
	created_at: number;
	archived?: number;
};

export type ProjectConfig = {
	source?: { type?: string; build_dir?: string; dir?: string; merge_ranks?: boolean };
	adapter?: string;
	exec?: {
		kernel_id?: string;
		kernel_dir?: string;
		state_dataset?: string;
		max_hours?: number;
		harvest_pattern?: string;
		command?: string;
		cwd?: string;
	};
	refill?: {
		enabled?: boolean;
		targets?: string[];
		max_steps?: number;
		queue?: string[];
		max_episodes?: number;
		max_hours?: number;
		overrides?: Record<string, number>;
	};
	stalled_progress_alerts?: boolean;
};

export type Run = {
	id: string;
	project_id: string;
	key: string;
	name: string | null;
	state: string;
	color?: string | null;
	config?: string | Record<string, unknown>;
	summary?: string | Record<string, unknown>;
	adapter?: string | null;
	created_at: number;
	updated_at: number;
	heartbeat_at?: number | null;
};

export type Artifact = {
	id: string;
	project_id: string;
	name: string;
	version: number;
	kind: string;
	uri: string;
	sha256?: string | null;
	size?: number | null;
	meta?: Record<string, unknown>;
	run_id?: string | null;
	created_at: number;
	aliases?: string[];
	stage?: string;
	links?: { run_id: string; role: string; run_key?: string; run_state?: string }[];
};

export type GitRepo = {
	project_id: string;
	url: string;
	branch: string;
	directory: string;
	state: 'syncing' | 'ready' | 'failed';
	commit: string;
	error: string;
	started_at: number;
	ended_at: number | null;
	updated_at: number;
};

export type DatasetVersion = {
	id: string;
	version: number;
	digest: string;
	n_files: number;
	size: number;
	note: string;
	created_at: number;
	manifest?: { path: string; sha256: string; size: number }[];
};

export type Dataset = {
	id: string;
	project_id: string;
	name: string;
	description: string;
	n_versions?: number;
	latest?: Partial<DatasetVersion> | null;
	versions?: DatasetVersion[];
	created_at: number;
};

export type SweepTrial = {
	id: string;
	index_no: number;
	params: Record<string, string | number | boolean>;
	state: string;
	claimed_by: string;
	rung?: number;
	resource?: number | null;
	run_id?: string | null;
	job_id?: string | null;
	note: string;
	created_at: number;
	updated_at: number;
};

export type Sweep = {
	id: string;
	project_id: string;
	name: string;
	method: 'grid' | 'random' | 'bayes' | 'optuna' | 'ray' | 'external';
	spec: {
		method: string;
		params: Record<string, (string | number | boolean)[]>;
		budget: number;
		seed: number;
		count: number;
		objective?: { metric: string; goal: 'min' | 'max' };
		early_stop?: { patience: number; min_delta: number; target?: number };
		pruning?: { min_trials: number; min_delta: number };
		halving?: { factor: number; rounds: number; start_resource: number; scale: number };
	};
	state: 'open' | 'closed' | 'stopped';
	counts: Record<string, number>;
	trials?: SweepTrial[];
	created_at: number;
	updated_at: number;
};

export type LlmSpan = {
	id: string;
	trace_id: string;
	span_id: string;
	parent_id: string;
	name: string;
	kind: string;
	model: string;
	status: string;
	started_at: number;
	ended_at: number | null;
	input_tokens: number;
	output_tokens: number;
	cost: number;
	attributes: Record<string, unknown>;
	run_id?: string | null;
};

export type LlmScore = {
	id: string;
	trace_id: string;
	span_id: string;
	score: number;
	comment: string;
	created_at: number;
};

export type LlmTrace = {
	trace_id: string;
	spans: number;
	started_at: number;
	ended_at: number;
	duration: number;
	input_tokens: number;
	output_tokens: number;
	cost: number;
	worst_status: string;
	scores: number;
	avg_score: number | null;
	models: string;
};

export type Media = {
	id: string;
	key: string;
	step: number;
	mime: string;
	size: number;
	sha256: string;
	created_at: number;
};

export type Panel = {
	id: string;
	panel: string;
	x: number;
	y: number;
	w: number;
	h: number;
	config?: Record<string, any>;
};

export type LayoutDoc = { name?: string; title?: string; panels: Panel[] };

export type PanelSpec = {
	type: string;
	title: string;
	description: string;
	fields: { name: string; label: string; type: string; default?: any; options?: string[] }[];
};

export type FlowNode = {
	id: string;
	type: string;
	position: { x: number; y: number };
	data: Record<string, any>;
};

export type FlowDoc = { nodes: FlowNode[]; edges: any[] };

export type Flow = {
	id: string;
	project_id: string;
	name: string;
	doc: FlowDoc;
	version: number;
	updated_at: number;
};

export type Graph = {
	id: string;
	project_id: string;
	name: string;
	doc: FlowDoc;
	version: number;
	updated_at: number;
};

export type GraphNodeRun = {
	node_id: string;
	state: 'pending' | 'running' | 'succeeded' | 'failed' | 'skipped' | 'canceled';
	attempt: number;
	run_id?: string | null;
	job_id?: string | null;
	error: string;
	output: Record<string, any>;
	started_at?: number | null;
	ended_at?: number | null;
};

export type GraphRun = {
	id: string;
	graph_id: string;
	project_id: string;
	trigger: string;
	status: 'running' | 'succeeded' | 'failed' | 'canceled';
	version: number;
	ctx: Record<string, any>;
	started_at: number;
	ended_at?: number | null;
	error: string;
	nodes: GraphNodeRun[];
};

export type Decision = {
	decision: string | null;
	patch: Record<string, unknown>;
	actions: { action: string; value: unknown }[];
	annotations: string[];
	notifications: unknown[];
	blacklist: string[];
	trace: { node: string; type: string; port: string; value: unknown; in: string | null }[];
	reason: string;
};
export type Invite = {
	id: string;
	prefix: string;
	email: string | null;
	note: string;
	created_by: string;
	created_by_email?: string | null;
	created_at: number;
	expires_at: number | null;
	used_by: string | null;
	used_by_email?: string | null;
	used_at: number | null;
	revoked_at: number | null;
	status: 'pending' | 'used' | 'expired' | 'revoked';
};

export type AdminUser = {
	id: string;
	email: string;
	name: string;
	is_admin: boolean;
	created_at: number;
	last_login_at: number | null;
};

export type AdapterField = {
	name: string;
	label: string;
	type?: 'text' | 'number' | 'account' | 'select' | 'bool';
	provider?: string;
	options?: string[];
	default?: string | number;
	placeholder?: string;
	help?: string;
	required?: boolean;
};

export type ComputeAccount = {
	id: string;
	provider: 'kaggle' | 'colab';
	label: string;
	username: string;
	is_default: boolean;
	kind: string;
	created_at: number;
	updated_at: number;
	last_checked_at: number | null;
	last_status: 'ok' | 'error' | 'unchecked';
	last_error: string;
};

export type ComputeAccountSummary = {
	id: string;
	provider: string;
	label: string;
	username: string;
	is_default: boolean;
};

export type AdapterSchema = {
	name: string;
	label: string;
	description?: string;
	fields: AdapterField[];
	custom?: boolean;
	file?: string;
	error?: string;
};

export type AlertField = {
	name: string;
	label: string;
	type?: 'text' | 'number';
	required?: boolean;
	placeholder?: string;
	help?: string;
	multiline?: boolean;
};

export type AlertChannelType = {
	name: string;
	label: string;
	description?: string;
	fields: AlertField[];
};

export type AlertChannel = {
	id: string;
	name: string;
	type: string;
	[key: string]: unknown;
};

export type ConfiguredAlert = { name: string; type: string };

export type Task = {
	id: string;
	project_id: string;
	title: string;
	body: string;
	status: 'backlog' | 'ready' | 'doing' | 'review' | 'done';
	priority: number;
	assignee_id: string | null;
	assignee_name?: string | null;
	assignee_email?: string | null;
	run_id: string | null;
	position: number;
	created_at: number;
	updated_at: number;
};

export type DashboardPreset = {
	kind: string;
	label: string;
	description: string;
};

export type SourceField = {
	name: string;
	label: string;
	type?: 'text' | 'number' | 'bool';
	required?: boolean;
	placeholder?: string;
	default?: string | number | boolean;
	help?: string;
};

export type SourceSchema = {
	type: string;
	label: string;
	description: string;
	fields: SourceField[];
};

export type ProfileRunCard = { label: string; key: string; max?: string };

export type Profile = {
	key: string;
	label: string;
	description: string;
	source_types: string[];
	default_flows: string[];
	layout: string;
	run_cards: ProfileRunCard[];
	metric_keys: string[];
	table_labels: Record<string, string>;
	progress: string;
	progress_plural: string;
	target_label: string;
	placeholders: Record<string, string>;
	notes: string[];
};
