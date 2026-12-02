<script lang="ts">
	import { page } from '$app/state';
	import { api, apiErrorMessage } from '#lib/api';
	import Badge from '#lib/components/ui/badge.svelte';
	import Button from '#lib/components/ui/button.svelte';
	import Card from '#lib/components/ui/card.svelte';
	import Input from '#lib/components/ui/input.svelte';
	import Label from '#lib/components/ui/label.svelte';
	import type { LlmScore, LlmSpan, LlmTrace, Project } from '#lib/types';
	import { ago } from '#lib/format';
	import { BrainCircuit, ListChecks, Play, Plus, RefreshCw, Trash2 } from 'lucide-svelte';

	type EvalItem = { id: string; index_no: number; input: string; expected: string };
	type EvalResult = {
		id: string;
		index_no: number;
		output: string;
		score: number | null;
		passed: number | null;
		comment: string;
	};
	type EvalRun = {
		id: string;
		state: string;
		n_items: number;
		n_scored: number;
		mean_score: number | null;
		pass_rate: number | null;
		threshold: number | null;
		error: string;
		created_at: number;
		results?: EvalResult[];
	};
	type EvalSet = {
		id: string;
		name: string;
		description: string;
		n_items: number;
		items?: EvalItem[];
		last_run?: { run_id: string; state: string; mean_score: number | null; pass_rate: number | null } | null;
	};

	let project = $state<Project | null>(null);
	let traces = $state<LlmTrace[]>([]);
	let selected = $state<string | null>(null);
	let detail = $state<{ trace_id: string; spans: LlmSpan[]; scores: LlmScore[] } | null>(null);
	let error = $state('');
	let busy = $state(false);
	let score = $state({ value: '5', comment: '' });

	let sets = $state<EvalSet[]>([]);
	let selectedSet = $state<EvalSet | null>(null);
	let evalRun = $state<EvalRun | null>(null);
	let setOpen = $state(false);
	let setForm = $state({
		name: '',
		description: '',
		items: '[\n  {"input": "What is 2+2?", "expected": "4"}\n]'
	});
	let runForm = $state({ limit: '50', threshold: '' });

	async function load() {
		try {
			const { projects } = await api.get<{ projects: Project[] }>('/api/v1/projects');
			project = projects.find((p) => p.slug === page.params.project || p.id === page.params.project) ?? null;
			if (!project) return;
			traces = (await api.get<{ traces: LlmTrace[] }>(`/api/v1/projects/${project.id}/llm/traces`)).traces;
			await loadSets();
			if (selected) await pick(selected);
			else if (traces.length) await pick(traces[0].trace_id);
		} catch (err) {
			error = apiErrorMessage(err);
		}
	}

	async function loadSets() {
		if (!project) return;
		sets = (await api.get<{ sets: EvalSet[] }>(`/api/v1/projects/${project.id}/llm/eval-sets`)).sets;
		if (selectedSet) await pickSet(selectedSet.id);
	}

	async function pickSet(id: string) {
		selectedSet = await api.get<EvalSet>(`/api/v1/llm/eval-sets/${id}`);
		evalRun = null;
	}

	async function createSet() {
		if (!project || !setForm.name.trim()) return;
		busy = true;
		error = '';
		try {
			const items = JSON.parse(setForm.items || '[]');
			const made = await api.post<EvalSet>(`/api/v1/projects/${project.id}/llm/eval-sets`, {
				name: setForm.name.trim(),
				description: setForm.description,
				items
			});
			setOpen = false;
			setForm.name = '';
			await loadSets();
			await pickSet(made.id);
		} catch (err) {
			error = err instanceof SyntaxError ? `Items must be JSON: ${err.message}` : apiErrorMessage(err);
		} finally {
			busy = false;
		}
	}

	async function runSet() {
		if (!selectedSet) return;
		busy = true;
		error = '';
		try {
			const body: Record<string, unknown> = { limit: Number(runForm.limit || 50) };
			if (runForm.threshold.trim()) body.threshold = Number(runForm.threshold);
			const finished = await api.post<EvalRun>(`/api/v1/llm/eval-sets/${selectedSet.id}/runs`, body);
			await loadSets();
			selectedSet = await api.get<EvalSet>(`/api/v1/llm/eval-sets/${selectedSet.id}`);
			evalRun = finished;
		} catch (err) {
			error = apiErrorMessage(err);
		} finally {
			busy = false;
		}
	}

	async function removeSet(item: EvalSet) {
		if (!confirm(`Delete eval set ${item.name}?`)) return;
		await api.del(`/api/v1/llm/eval-sets/${item.id}`);
		if (selectedSet?.id === item.id) {
			selectedSet = null;
			evalRun = null;
		}
		await loadSets();
	}

	function percent(value: number | null | undefined) {
		return value === null || value === undefined ? '—' : `${Math.round(value * 100)}%`;
	}

	async function pick(traceId: string) {
		if (!project) return;
		selected = traceId;
		try {
			detail = await api.get(`/api/v1/projects/${project.id}/llm/traces/${encodeURIComponent(traceId)}`);
		} catch (err) {
			error = apiErrorMessage(err);
		}
	}

	async function submitScore() {
		if (!project || !selected) return;
		busy = true;
		error = '';
		try {
			await api.post(`/api/v1/projects/${project.id}/llm/traces/${encodeURIComponent(selected)}/scores`, {
				score: Number(score.value),
				comment: score.comment
			});
			score.comment = '';
			await load();
		} catch (err) {
			error = apiErrorMessage(err);
		} finally {
			busy = false;
		}
	}

	async function runJudge() {
		if (!project || !selected) return;
		busy = true;
		error = '';
		try {
			await api.post(`/api/v1/projects/${project.id}/llm/traces/${encodeURIComponent(selected)}/judge`, {});
			await load();
		} catch (err) {
			error = apiErrorMessage(err);
		} finally {
			busy = false;
		}
	}

	function money(value: number) {
		return value ? `$${value.toFixed(4)}` : '—';
	}

	load();
</script>

<svelte:head><title>LLM traces · {project?.name ?? 'Project'}</title></svelte:head>

<div class="mx-auto max-w-6xl px-3 py-4 sm:px-6 sm:py-6">
	<header class="flex flex-wrap items-end justify-between gap-3">
		<div>
			<p class="text-xs text-muted-foreground">{project?.name}</p>
			<h1 class="text-xl font-semibold tracking-tight">LLM traces</h1>
			<p class="mt-1 text-xs text-muted-foreground">
				One row per trace: how long a prompt took, which model answered, what it cost, and how a person rated it.
			</p>
		</div>
		<Button variant="outline" size="sm" onclick={load}><RefreshCw size={13} /> Refresh</Button>
	</header>

	{#if error}<p class="mt-4 rounded-md border border-destructive/30 bg-destructive/10 px-3 py-2 text-xs text-destructive">{error}</p>{/if}

	<div class="mt-4 grid gap-3 lg:grid-cols-[340px_1fr]">
		<Card title="Traces" description={`${traces.length} recent`} padded={false}>
			<div class="max-h-[32rem] divide-y divide-border/40 overflow-y-auto">
				{#each traces as trace (trace.trace_id)}
					<button
						type="button"
						class="flex w-full items-center gap-2 px-3 py-2.5 text-left text-xs hover:bg-muted/50"
						class:bg-muted={selected === trace.trace_id}
						onclick={() => pick(trace.trace_id)}
					>
						<BrainCircuit size={13} class="shrink-0 text-muted-foreground" />
						<span class="min-w-0 flex-1">
							<span class="block truncate font-mono text-[11px]">{trace.trace_id}</span>
							<span class="block text-[10px] text-muted-foreground">
								{trace.spans} spans · {trace.duration.toFixed(1)}s · {trace.models || 'no model'}
							</span>
						</span>
						<Badge tone={trace.worst_status === 'error' ? 'danger' : 'success'}>{trace.worst_status}</Badge>
					</button>
				{:else}
					<p class="px-3 py-6 text-center text-[11px] text-muted-foreground">
						No traces yet. Post spans to /api/v1/projects/{project?.id}/llm/spans.
					</p>
				{/each}
			</div>
		</Card>

		{#if detail}
			<div class="min-w-0 space-y-3">
				<Card title={detail.trace_id} description={`${detail.spans.length} spans · ${detail.scores.length} scores`} padded={false}>
					<div class="overflow-x-auto">
						<table class="w-full text-left text-xs">
							<thead class="border-b border-border text-[11px] text-muted-foreground">
								<tr>
									<th class="px-4 py-2 font-medium">Span</th>
									<th class="px-3 py-2 font-medium">Kind</th>
									<th class="px-3 py-2 font-medium">Model</th>
									<th class="px-3 py-2 font-medium">Tokens</th>
									<th class="px-3 py-2 font-medium">Cost</th>
									<th class="px-3 py-2 font-medium">Status</th>
								</tr>
							</thead>
							<tbody>
								{#each detail.spans as span (span.span_id)}
									<tr class="border-b border-border/40 last:border-0" style:padding-left={`${span.parent_id ? 12 : 0}px`}>
										<td class="px-4 py-2 font-mono text-[11px]">
											{span.parent_id ? '↳ ' : ''}{span.name}
										</td>
										<td class="px-3 py-2 text-muted-foreground">{span.kind}</td>
										<td class="px-3 py-2 text-muted-foreground">{span.model || '—'}</td>
										<td class="px-3 py-2 text-muted-foreground">{span.input_tokens} in / {span.output_tokens} out</td>
										<td class="px-3 py-2 text-muted-foreground">{money(span.cost)}</td>
										<td class="px-3 py-2"><Badge tone={span.status === 'error' ? 'danger' : 'success'}>{span.status}</Badge></td>
									</tr>
								{/each}
							</tbody>
						</table>
					</div>
				</Card>

				<Card title="Scores" description="A person's rating, or the project's own judge command">
					<div class="grid gap-2 sm:grid-cols-[110px_1fr_auto]">
						<div>
							<Label for="score">Score</Label>
							<Input id="score" bind:value={score.value} />
						</div>
						<div>
							<Label for="comment">Comment</Label>
							<Input id="comment" bind:value={score.comment} placeholder="What worked or did not" />
						</div>
						<div class="flex flex-wrap items-end gap-1">
							<Button disabled={busy} onclick={submitScore}>Add score</Button>
							<Button
								variant="outline"
								disabled={busy}
								title="Scores this trace with config.judge.command"
								onclick={runJudge}
							><BrainCircuit size={13} /> Run judge</Button>
						</div>
					</div>
					{#if detail.scores.length}
						<ul class="mt-3 divide-y divide-border/40 text-xs">
							{#each detail.scores as item (item.id)}
								<li class="flex items-start justify-between gap-3 py-1.5">
									<span class="text-muted-foreground">{item.comment || 'No comment'}</span>
									<span class="shrink-0 font-medium">{item.score} · {ago(item.created_at)}</span>
								</li>
							{/each}
						</ul>
					{/if}
				</Card>
			</div>
		{:else}
			<Card>
				<p class="py-8 text-center text-xs text-muted-foreground">Pick a trace to see its spans.</p>
			</Card>
		{/if}
	</div>

	<div class="mt-3">
		<Card title="Eval sets" description="Named item lists scored by config.eval.command" padded={false}>
			<div class="flex flex-wrap items-center justify-between gap-2 border-b border-border px-4 py-2">
				<p class="text-[11px] text-muted-foreground">
					The command reads <code>{'{rubric, set, item}'}</code> on stdin and prints output, score and comment.
				</p>
				<Button size="sm" variant="outline" onclick={() => (setOpen = !setOpen)}>
					<Plus size={12} /> New set
				</Button>
			</div>
			{#if setOpen}
				<div class="space-y-2 border-b border-border px-4 py-3">
					<div class="grid gap-2 sm:grid-cols-2">
						<div>
							<Label for="setname">Name</Label>
							<Input id="setname" bind:value={setForm.name} placeholder="smoke" />
						</div>
						<div>
							<Label for="setdesc">Description</Label>
							<Input id="setdesc" bind:value={setForm.description} placeholder="what this set checks" />
						</div>
					</div>
					<div>
						<Label for="setitems">Items</Label>
						<textarea
							id="setitems"
							class="mt-1 block h-32 w-full rounded-md border border-border bg-background px-2 py-1.5 font-mono text-[11px]"
							bind:value={setForm.items}
						></textarea>
						<p class="mt-1 text-[10px] text-muted-foreground">
							JSON list of objects with input, and optional expected and meta.
						</p>
					</div>
					<div class="flex justify-end gap-2">
						<Button variant="ghost" size="sm" onclick={() => (setOpen = false)}>Cancel</Button>
						<Button size="sm" disabled={busy || !setForm.name.trim()} onclick={createSet}>Create</Button>
					</div>
				</div>
			{/if}
			<div class="grid gap-0 lg:grid-cols-[300px_1fr]">
				<div class="max-h-96 divide-y divide-border/40 overflow-y-auto lg:border-r lg:border-border">
					{#each sets as entry (entry.id)}
						<button
							type="button"
							class="flex w-full items-start gap-2 px-3 py-2.5 text-left text-xs hover:bg-muted/50"
							class:bg-muted={selectedSet?.id === entry.id}
							onclick={() => pickSet(entry.id)}
						>
							<ListChecks size={13} class="mt-0.5 shrink-0 text-muted-foreground" />
							<span class="min-w-0 flex-1">
								<span class="block truncate font-medium">{entry.name}</span>
								<span class="block text-[10px] text-muted-foreground">
									{entry.n_items} items{#if entry.last_run} · last {entry.last_run.state}, mean {entry.last_run.mean_score === null ? '—' : entry.last_run.mean_score.toFixed(2)}{/if}
								</span>
							</span>
						</button>
					{:else}
						<p class="px-3 py-6 text-center text-[11px] text-muted-foreground">No eval sets yet.</p>
					{/each}
				</div>
				<div class="min-w-0">
					{#if selectedSet}
						<div class="flex flex-wrap items-center justify-between gap-2 border-b border-border px-4 py-2">
							<p class="text-[11px] text-muted-foreground">
								{selectedSet.description || `${selectedSet.items?.length ?? 0} items`}
							</p>
							<div class="flex flex-wrap items-end gap-2">
								<div class="w-20">
									<Label for="evlimit">Limit</Label>
									<Input id="evlimit" bind:value={runForm.limit} />
								</div>
								<div class="w-24">
									<Label for="evthr">Threshold</Label>
									<Input id="evthr" bind:value={runForm.threshold} placeholder="none" />
								</div>
								<Button size="sm" variant="outline" disabled={busy} onclick={runSet}>
									<Play size={12} /> Run
								</Button>
								<Button size="icon" variant="ghost" title="Delete set" onclick={() => removeSet(selectedSet!)}>
									<Trash2 size={13} />
								</Button>
							</div>
						</div>
						{#if evalRun}
							<div class="flex flex-wrap items-center gap-2 border-b border-border px-4 py-2 text-[11px]">
								<Badge tone={evalRun.state === 'complete' ? 'success' : evalRun.state === 'failed' ? 'danger' : 'muted'}>
									{evalRun.state}
								</Badge>
								<span>{evalRun.n_scored}/{evalRun.n_items} scored</span>
								<span>mean {evalRun.mean_score === null ? '—' : evalRun.mean_score.toFixed(3)}</span>
								{#if evalRun.threshold !== null}
									<span>pass {percent(evalRun.pass_rate)} at {evalRun.threshold}</span>
								{/if}
								{#if evalRun.error}<span class="text-destructive">{evalRun.error}</span>{/if}
							</div>
							<div class="max-h-80 overflow-auto">
								<table class="w-full text-left text-xs">
									<thead class="border-b border-border text-[11px] text-muted-foreground">
										<tr>
											<th class="px-4 py-2 font-medium">#</th>
											<th class="px-3 py-2 font-medium">Output</th>
											<th class="px-3 py-2 font-medium">Score</th>
											<th class="px-3 py-2 font-medium">Comment</th>
										</tr>
									</thead>
									<tbody>
										{#each evalRun.results ?? [] as row (row.id)}
											<tr class="border-b border-border/40 last:border-0">
												<td class="px-4 py-2 font-mono text-muted-foreground">{row.index_no}</td>
												<td class="max-w-md truncate px-3 py-2 font-mono text-[11px]">{row.output || '—'}</td>
												<td class="px-3 py-2">{row.score === null ? '—' : row.score}</td>
												<td class="px-3 py-2 text-muted-foreground">{row.comment || '—'}</td>
											</tr>
										{/each}
									</tbody>
								</table>
							</div>
						{:else if selectedSet.items?.length}
							<div class="max-h-80 overflow-auto">
								<table class="w-full text-left text-xs">
									<thead class="border-b border-border text-[11px] text-muted-foreground">
										<tr>
											<th class="px-4 py-2 font-medium">#</th>
											<th class="px-3 py-2 font-medium">Input</th>
											<th class="px-3 py-2 font-medium">Expected</th>
										</tr>
									</thead>
									<tbody>
										{#each selectedSet.items as item (item.id)}
											<tr class="border-b border-border/40 last:border-0">
												<td class="px-4 py-2 font-mono text-muted-foreground">{item.index_no}</td>
												<td class="px-3 py-2 font-mono text-[11px]">{item.input}</td>
												<td class="px-3 py-2 text-muted-foreground">{item.expected || '—'}</td>
											</tr>
										{/each}
									</tbody>
								</table>
							</div>
						{/if}
					{:else}
						<p class="px-4 py-8 text-center text-xs text-muted-foreground">
							Pick a set to see its items and runs.
						</p>
					{/if}
				</div>
			</div>
		</Card>
	</div>
</div>