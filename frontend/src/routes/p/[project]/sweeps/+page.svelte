<script lang="ts">
	import { page } from '$app/state';
	import { api, apiErrorMessage } from '#lib/api';
	import { computeParamImportance } from '#lib/analysis';
	import Chart from '#lib/components/Chart.svelte';
	import Badge from '#lib/components/ui/badge.svelte';
	import Button from '#lib/components/ui/button.svelte';
	import Card from '#lib/components/ui/card.svelte';
	import Dialog from '#lib/components/ui/dialog.svelte';
	import Input from '#lib/components/ui/input.svelte';
	import Label from '#lib/components/ui/label.svelte';
	import Select from '#lib/components/ui/select.svelte';
	import type { Project, Run, Sweep, SweepTrial } from '#lib/types';
	import { ago } from '#lib/format';
	import { Plus, RefreshCw, SlidersHorizontal, Trash2, Zap } from 'lucide-svelte';

	let project = $state<Project | null>(null);
	let sweeps = $state<Sweep[]>([]);
	let runs = $state<Run[]>([]);
	let selected = $state<Sweep | null>(null);
	let importanceMetric = $state('');
	let error = $state('');
	let open = $state(false);
	let busy = $state(false);
	let form = $state({
		name: '',
		method: 'grid',
		paramsText: '{"lr": [0.001, 0.0005], "batch": [32, 64]}',
		budget: '',
		seed: '0',
		command: '',
		objective: '',
		goal: 'min',
		early: false,
		patience: '5',
		minDelta: '',
		target: '',
		prune: false,
		minTrials: '2',
		pruneDelta: '',
		halving: false,
		factor: '3',
		rounds: '3',
		startResource: '5',
		scale: '3'
	});
	const external = $derived(['optuna', 'ray', 'external'].includes(form.method));
	const bayes = $derived(form.method === 'bayes');
	const wantsObjective = $derived(bayes || form.early || form.prune || form.halving);
	const missingObjective = $derived(wantsObjective && !form.objective.trim());

	const counts = $derived(selected?.counts ?? {});
	const terminal = new Set(['complete', 'failed', 'canceled']);

	async function load() {
		try {
			const { projects } = await api.get<{ projects: Project[] }>('/api/v1/projects');
			project = projects.find((p) => p.slug === page.params.project || p.id === page.params.project) ?? null;
			if (!project) return;
			const [sweepsOut, runsOut] = await Promise.all([
				api.get<{ sweeps: Sweep[] }>(`/api/v1/projects/${project.id}/sweeps`),
				api.get<{ runs: Run[] }>(`/api/v1/projects/${project.id}/runs`).catch(() => ({ runs: [] as Run[] }))
			]);
			sweeps = sweepsOut.sweeps;
			runs = runsOut.runs;
			if (selected) await pick(selected.id);
		} catch (err) {
			error = apiErrorMessage(err);
		}
	}

	async function pick(id: string) {
		selected = await api.get<Sweep>(`/api/v1/sweeps/${id}`);
	}

	const runById = $derived(new Map(runs.map((r) => [r.id, r])));
	const summaryMetrics = $derived.by(() => {
		const keys = new Set<string>();
		for (const trial of selected?.trials ?? []) {
			if (!trial.run_id) continue;
			const r = runById.get(trial.run_id);
			const sum = r?.summary && typeof r.summary === 'object' ? (r.summary as Record<string, any>) : {};
			for (const [k, v] of Object.entries(sum)) {
				if (typeof v === 'number' && Number.isFinite(v)) keys.add(k);
			}
		}
		return [...keys].sort();
	});
	const activeObjectiveMetric = $derived(
		importanceMetric || selected?.spec?.objective?.metric || summaryMetrics[0] || ''
	);
	const paramImportance = $derived.by(() => {
		if (!selected || !activeObjectiveMetric) return [];
		const rows = (selected.trials ?? []).map((t) => {
			const r = t.run_id ? runById.get(t.run_id) : null;
			const sum = r?.summary && typeof r.summary === 'object' ? (r.summary as Record<string, any>) : {};
			const val = sum[activeObjectiveMetric];
			return {
				params: t.params ?? {},
				target: typeof val === 'number' && Number.isFinite(val) ? val : null
			};
		});
		return computeParamImportance(rows);
	});
	const importanceChartOption = $derived.by(() => {
		if (!paramImportance.length) return {};
		const reversed = [...paramImportance].reverse();
		return {
			animation: false,
			grid: { left: 110, right: 24, top: 12, bottom: 24 },
			tooltip: {
				trigger: 'axis',
				axisPointer: { type: 'shadow' },
				valueFormatter: (v: any) => (typeof v === 'number' ? v.toFixed(3) : v)
			},
			xAxis: {
				type: 'value',
				min: -1,
				max: 1,
				axisLine: { lineStyle: { color: '#3a3c43' } },
				splitLine: { lineStyle: { color: '#26272c' } },
				axisLabel: { color: '#8b8d98', fontSize: 10 }
			},
			yAxis: {
				type: 'category',
				data: reversed.map((i) => i.param),
				axisLine: { lineStyle: { color: '#3a3c43' } },
				axisLabel: { color: '#c8cad0', fontSize: 11 }
			},
			series: [
				{
					name: 'Pearson r',
					type: 'bar',
					barMaxWidth: 18,
					data: reversed.map((i) => ({
						value: Number(i.correlation.toFixed(3)),
						itemStyle: { color: i.correlation >= 0 ? '#34d399' : '#fb7185' }
					}))
				}
			]
		};
	});

	async function create() {
		if (!project || !form.name.trim()) return;
		busy = true;
		error = '';
		try {
			const params = JSON.parse(form.paramsText || '{}');
			const body: Record<string, unknown> = {
				name: form.name.trim(),
				method: form.method,
				params,
				seed: Number(form.seed || 0)
			};
			if (form.budget.trim()) body.budget = Number(form.budget);
			if (external) body.command = form.command.trim();
			if (wantsObjective) body.objective = { metric: form.objective.trim(), goal: form.goal };
			if (form.early) {
				const stop: Record<string, unknown> = { patience: Number(form.patience || 5) };
				if (form.minDelta.trim()) stop.min_delta = Number(form.minDelta);
				if (form.target.trim()) stop.target = Number(form.target);
				body.early_stop = stop;
			}
			if (form.prune) {
				const rule: Record<string, unknown> = { min_trials: Number(form.minTrials || 2) };
				if (form.pruneDelta.trim()) rule.min_delta = Number(form.pruneDelta);
				body.pruning = rule;
			}
			if (form.halving) {
				body.halving = {
					factor: Number(form.factor || 3),
					rounds: Number(form.rounds || 3),
					start_resource: Number(form.startResource || 5),
					scale: Number(form.scale || 3)
				};
			}
			const made = await api.post<Sweep>(`/api/v1/projects/${project.id}/sweeps`, body);
			open = false;
			form.name = '';
			await load();
			await pick(made.id);
		} catch (err) {
			error = apiErrorMessage(err);
		} finally {
			busy = false;
		}
	}

	async function claim() {
		if (!selected) return;
		try {
			const out = await api.post<{ trial: SweepTrial | null }>(
				`/api/v1/sweeps/${selected.id}/claim`,
				{ worker: 'ui' }
			);
			if (!out.trial) error = 'No pending trials left.';
			await load();
		} catch (err) {
			error = apiErrorMessage(err);
		}
	}

	async function nextTrial() {
		if (!selected) return;
		busy = true;
		error = '';
		try {
			await api.post(`/api/v1/sweeps/${selected.id}/next`, {});
			await load();
		} catch (err) {
			error = apiErrorMessage(err);
		} finally {
			busy = false;
		}
	}

	async function setState(trial: SweepTrial, state: string) {
		if (!selected) return;
		busy = true;
		error = '';
		try {
			await api.post(`/api/v1/sweeps/${selected.id}/trials/${trial.id}`, { state });
			await load();
		} catch (err) {
			error = apiErrorMessage(err);
		} finally {
			busy = false;
		}
	}

	async function remove(item: Sweep) {
		if (!project || !confirm(`Delete sweep ${item.name}?`)) return;
		await api.del(`/api/v1/sweeps/${item.id}`);
		if (selected?.id === item.id) selected = null;
		await load();
	}

	function tone(state: string) {
		if (state === 'complete') return 'success';
		if (state === 'failed') return 'danger';
		if (state === 'canceled') return 'muted';
		if (state === 'running') return 'primary';
		if (state === 'claimed') return 'warning';
		return 'info';
	}

	function summary(trial: SweepTrial) {
		return Object.entries(trial.params)
			.map(([key, value]) => `${key}=${value}`)
			.join(' · ');
	}

	load();
</script>

<svelte:head><title>Sweeps · {project?.name ?? 'Project'}</title></svelte:head>

<div class="mx-auto max-w-6xl px-3 py-4 sm:px-6 sm:py-6">
	<header class="flex flex-wrap items-end justify-between gap-3">
		<div>
			<p class="text-xs text-muted-foreground">{project?.name}</p>
			<h1 class="text-xl font-semibold tracking-tight">Sweeps</h1>
			<p class="mt-1 text-xs text-muted-foreground">
				A sweep expands a search space into trials once. Any worker claims the next trial, runs it and records the run it produced.
			</p>
		</div>
		<Button size="sm" onclick={() => (open = true)}><Plus size={13} /> New sweep</Button>
	</header>

	{#if error}<p class="mt-4 rounded-md border border-destructive/30 bg-destructive/10 px-3 py-2 text-xs text-destructive">{error}</p>{/if}

	<div class="mt-4 grid gap-3 lg:grid-cols-[300px_1fr]">
		<Card title="Sweeps" description={`${sweeps.length} total`} padded={false}>
			<div class="max-h-96 divide-y divide-border/40 overflow-y-auto">
				{#each sweeps as item (item.id)}
					<button
						type="button"
						class="flex w-full items-center gap-2 px-3 py-2.5 text-left text-xs hover:bg-muted/50"
						class:bg-muted={selected?.id === item.id}
						onclick={() => pick(item.id)}
					>
						<SlidersHorizontal size={13} class="shrink-0 text-muted-foreground" />
						<span class="min-w-0 flex-1">
							<span class="block truncate font-medium">{item.name}</span>
							<span class="block text-[10px] text-muted-foreground">
								{item.method} · {item.counts.total ?? 0} trials · {item.state}
							</span>
						</span>
					</button>
				{:else}
					<p class="px-3 py-6 text-center text-[11px] text-muted-foreground">No sweeps yet.</p>
				{/each}
			</div>
		</Card>

		<div class="min-w-0 space-y-3">
			{#if selected}
				<Card title={selected.name} description={`${selected.method} over ${Object.keys(selected.spec.params ?? {}).length} parameters`} padded={false}>
					<div class="flex flex-wrap items-center justify-between gap-2 border-b border-border px-4 py-2">
						<div class="flex flex-wrap items-center gap-2 text-[11px]">
							<Badge tone={selected.state === 'open' ? 'primary' : 'muted'}>{selected.state}</Badge>
							<Badge tone="success">{counts.complete ?? 0} complete</Badge>
							<Badge tone="warning">{counts.claimed ?? 0} claimed</Badge>
							<Badge tone="danger">{counts.failed ?? 0} failed</Badge>
							<span class="text-muted-foreground">{counts.pending ?? 0} pending · budget {selected.spec.budget} of {selected.spec.count}</span>
							{#if selected.spec.early_stop}
								<span class="text-muted-foreground">
									stop after {selected.spec.early_stop.patience} stalled{#if selected.spec.early_stop.target !== undefined} · target {selected.spec.early_stop.target}{/if}
								</span>
							{/if}
							{#if selected.spec.pruning}
								<span class="text-muted-foreground">
									prune below median of {selected.spec.pruning.min_trials} finished
								</span>
							{/if}
							{#if selected.spec.halving}
								<span class="text-muted-foreground">
									halving {selected.spec.halving.rounds} rounds from {selected.spec.halving.start_resource}
								</span>
							{/if}
						</div>
						<div class="flex gap-2">
							<Button variant="outline" size="sm" onclick={claim}><RefreshCw size={12} /> Claim next</Button>
							{#if selected.method === 'bayes'}
								<Button variant="outline" size="sm" disabled={busy} onclick={nextTrial}>
									<Zap size={12} /> Suggest next
								</Button>
							{/if}
							<Button variant="ghost" size="icon" title="Delete sweep" onclick={() => remove(selected!)}><Trash2 size={13} /></Button>
						</div>
					</div>
					<div class="overflow-x-auto">
						<table class="w-full text-left text-xs">
							<thead class="border-b border-border text-[11px] text-muted-foreground">
								<tr>
									<th class="px-4 py-2 font-medium">#</th>
									<th class="px-3 py-2 font-medium">Parameters</th>
									<th class="px-3 py-2 font-medium">State</th>
									<th class="px-3 py-2 font-medium">Run</th>
									<th class="px-3 py-2 font-medium">Worker</th>
									<th class="px-3 py-2 font-medium">Updated</th>
									<th class="px-3 py-2 font-medium"></th>
								</tr>
							</thead>
							<tbody>
								{#each selected.trials ?? [] as trial (trial.id)}
									<tr class="border-b border-border/40 last:border-0">
										<td class="px-4 py-2 font-mono text-muted-foreground">{trial.index_no}</td>
										<td class="px-3 py-2 font-mono text-[11px]">
											{summary(trial)}
											{#if trial.rung !== undefined && (trial.rung > 0 || trial.resource)}
												<span class="mt-0.5 block text-[10px] text-muted-foreground">rung {trial.rung}{#if trial.resource} · {trial.resource} ep{/if}</span>
											{/if}
										</td>
										<td class="px-3 py-2">
											<Badge tone={tone(trial.state)}>{trial.state}</Badge>
											{#if trial.note}
												<span class="mt-0.5 block max-w-52 truncate text-[10px] text-muted-foreground" title={trial.note}>{trial.note}</span>
											{/if}
										</td>
										<td class="px-3 py-2">
											{#if trial.run_id}
												<a class="text-brand underline" href={`/p/${project?.slug}/runs/${trial.run_id}`}>open</a>
											{:else}
												<span class="text-muted-foreground">—</span>
											{/if}
										</td>
										<td class="px-3 py-2 text-muted-foreground">{trial.claimed_by || '—'}</td>
										<td class="px-3 py-2 text-muted-foreground">{ago(trial.updated_at)}</td>
										<td class="px-3 py-2">
											<div class="flex justify-end gap-1">
												{#if terminal.has(trial.state)}
													<Button variant="ghost" size="sm" disabled={busy} onclick={() => setState(trial, 'pending')}>Reopen</Button>
												{:else}
													<Button variant="outline" size="sm" disabled={busy} onclick={() => setState(trial, 'complete')}>Complete</Button>
													<Button variant="ghost" size="sm" disabled={busy} onclick={() => setState(trial, 'failed')}>Fail</Button>
												{/if}
											</div>
										</td>
									</tr>
								{:else}
									<tr><td colspan="7" class="px-4 py-6 text-muted-foreground">No trials.</td></tr>
								{/each}
							</tbody>
						</table>
					</div>
				</Card>

				{#if summaryMetrics.length}
					<Card title="Param Importance" description="Pearson correlation between numeric hyperparameters and target summary metric.">
						<div class="mb-3 flex flex-wrap items-center justify-between gap-2">
							<span class="text-xs text-muted-foreground">
								Target metric: <code class="font-mono text-foreground">{activeObjectiveMetric}</code>
							</span>
							<Select bind:value={importanceMetric} class="h-8 w-44 text-xs">
								{#each summaryMetrics as m (m)}
									<option value={m}>{m}</option>
								{/each}
							</Select>
						</div>
						{#if paramImportance.length}
							<Chart option={importanceChartOption} height={Math.max(180, paramImportance.length * 32 + 40)} />
						{:else}
							<p class="py-4 text-center text-xs text-muted-foreground">
								Need at least 3 completed trials with varying numeric parameters and logged summary values.
							</p>
						{/if}
					</Card>
				{/if}
			{:else}
				<Card>
					<p class="py-8 text-center text-xs text-muted-foreground">Pick a sweep to see its trials.</p>
				</Card>
			{/if}
		</div>
	</div>
</div>

<Dialog bind:open={open} title="New sweep" description="Grid takes the first budget combinations; random samples with the seed; bayes starts from five random trials and grows by expected improvement. Early stop cancels pending trials once the objective stalls or hits the target; pruning cancels a running trial that keeps losing to finished ones." wide>
	<div class="space-y-2">
		<div class="grid gap-2 sm:grid-cols-3">
			<div>
				<Label for="sname">Name</Label>
				<Input id="sname" bind:value={form.name} placeholder="lr-batch" />
			</div>
			<div>
				<Label for="smethod">Method</Label>
				<Select id="smethod" bind:value={form.method} class="h-8">
					<option value="grid">Grid</option>
					<option value="random">Random</option>
					<option value="bayes">Bayes (built-in)</option>
					<option value="optuna">Optuna</option>
					<option value="ray">Ray Tune</option>
					<option value="external">External command</option>
				</Select>
			</div>
			<div>
				<Label for="sseed">Seed</Label>
				<Input id="sseed" bind:value={form.seed} placeholder="0" />
			</div>
		</div>
		<div>
			<Label for="sparams">Parameters</Label>
			<textarea
				id="sparams"
				class="mt-1 block h-32 w-full rounded-md border border-border bg-background px-2 py-1.5 font-mono text-[11px]"
				bind:value={form.paramsText}
				placeholder="JSON object mapping each parameter to its values"
			></textarea>
			<p class="mt-1 text-[10px] text-muted-foreground">
				Example: lr with [0.001, 0.0005] and batch with [32, 64] is four grid trials.
			</p>
		</div>
		{#if wantsObjective}
			<div class="grid gap-2 sm:grid-cols-[1fr_140px]">
				<div>
					<Label for="sobjective">Objective metric</Label>
					<Input id="sobjective" bind:value={form.objective} placeholder="val_loss" />
					<p class="mt-1 text-[10px] text-muted-foreground">
						Read from each finished trial's run summary.
					</p>
				</div>
				<div>
					<Label for="sgoal">Goal</Label>
					<Select id="sgoal" bind:value={form.goal} class="h-8">
						<option value="min">Minimise</option>
						<option value="max">Maximise</option>
					</Select>
				</div>
			</div>
		{/if}
		<div class="rounded-md border border-border px-2.5 py-2">
			<label class="flex items-center gap-2 text-xs">
				<input type="checkbox" bind:checked={form.early} disabled={form.halving} class="h-3.5 w-3.5" />
				Stop early once the objective stalls or reaches a target
			</label>
			{#if form.early}
				<div class="mt-2 grid gap-2 sm:grid-cols-3">
					<div>
						<Label for="spatience">Patience</Label>
						<Input id="spatience" bind:value={form.patience} placeholder="5" />
					</div>
					<div>
						<Label for="smindelta">Min delta</Label>
						<Input id="smindelta" bind:value={form.minDelta} placeholder="0" />
					</div>
					<div>
						<Label for="starget">Target</Label>
						<Input id="starget" bind:value={form.target} placeholder="none" />
					</div>
				</div>
				<p class="mt-1 text-[10px] text-muted-foreground">
					Pending trials are canceled when the best value has not improved for this many scored trials, or when the target is met.
				</p>
			{/if}
		</div>
		<div class="rounded-md border border-border px-2.5 py-2">
			<label class="flex items-center gap-2 text-xs">
				<input type="checkbox" bind:checked={form.prune} disabled={form.halving} class="h-3.5 w-3.5" />
				Prune a running trial that trails the finished ones
			</label>
			{#if form.prune}
				<div class="mt-2 grid gap-2 sm:grid-cols-2">
					<div>
						<Label for="smintrials">Finished trials needed</Label>
						<Input id="smintrials" bind:value={form.minTrials} placeholder="2" />
					</div>
					<div>
						<Label for="sprunedelta">Min delta</Label>
						<Input id="sprunedelta" bind:value={form.pruneDelta} placeholder="0" />
					</div>
				</div>
				<p class="mt-1 text-[10px] text-muted-foreground">
					Each heartbeat compares the trial's live objective with the median of finished trials; a worse value cancels the trial and stops its session.
				</p>
			{/if}
		</div>
		<div class="rounded-md border border-border px-2.5 py-2">
			<label class="flex items-center gap-2 text-xs">
				<input type="checkbox" bind:checked={form.halving} disabled={form.early || form.prune} class="h-3.5 w-3.5" />
				Successive halving: promote the best trials to a larger budget
			</label>
			{#if form.halving}
				<div class="mt-2 grid gap-2 sm:grid-cols-4">
					<div>
						<Label for="sfactor">Keep 1 of</Label>
						<Input id="sfactor" bind:value={form.factor} placeholder="3" />
					</div>
					<div>
						<Label for="srounds">Rounds</Label>
						<Input id="srounds" bind:value={form.rounds} placeholder="3" />
					</div>
					<div>
						<Label for="sstart">First budget</Label>
						<Input id="sstart" bind:value={form.startResource} placeholder="5" />
					</div>
					<div>
						<Label for="sscale">Growth</Label>
						<Input id="sscale" bind:value={form.scale} placeholder="3" />
					</div>
				</div>
				<p class="mt-1 text-[10px] text-muted-foreground">
					Round 0 runs every trial at the first budget. When a round is fully terminal, the best 1 in {form.factor || 3} (by the objective) is queued again at {form.scale || 3}× the budget, for {form.rounds || 3} rounds. A launched trial uses its rung's budget as the step limit.
				</p>
			{/if}
		</div>
		{#if external}
			<div>
				<Label for="scommand">Suggester command</Label>
				<Input id="scommand" bind:value={form.command} placeholder="python tools/suggest.py" />
				<p class="mt-1 text-[10px] text-muted-foreground">
					Receives params, history, count and seed as JSON on stdin; prints a JSON list of parameter objects.
				</p>
			</div>
		{/if}
		<div class="w-40">
			<Label for="sbudget">Budget (optional)</Label>
			<Input id="sbudget" bind:value={form.budget} placeholder="all" />
		</div>
	</div>
	<footer class="mt-4 flex justify-end gap-2">
		<Button variant="ghost" onclick={() => (open = false)}>Cancel</Button>
		<Button
			onclick={create}
			disabled={busy || !form.name.trim() || (external && !form.command.trim())
				|| missingObjective}
		>Create</Button>
	</footer>
</Dialog>