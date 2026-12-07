<script lang="ts">
	import { page } from '$app/state';
	import { api, apiErrorMessage } from '#lib/api';
	import Badge from '#lib/components/ui/badge.svelte';
	import Button from '#lib/components/ui/button.svelte';
	import Card from '#lib/components/ui/card.svelte';
	import Dialog from '#lib/components/ui/dialog.svelte';
	import Input from '#lib/components/ui/input.svelte';
	import Label from '#lib/components/ui/label.svelte';
	import Select from '#lib/components/ui/select.svelte';
	import type { Artifact, Project } from '#lib/types';
	import { ago } from '#lib/format';
	import { Download, GitBranch, Package, Trash2, Upload } from 'lucide-svelte';

	const KINDS = ['file', 'model', 'dataset', 'figure', 'checkpoint', 'report'];
	const STAGES = ['candidate', 'staging', 'production', 'archived'];
	const stageTones: Record<string, 'muted' | 'info' | 'success' | 'warning'> = {
		candidate: 'muted',
		staging: 'info',
		production: 'success',
		archived: 'warning'
	};

	type Lineage = {
		nodes: { id: string; type: string; label: string; version?: number; kind?: string; state?: string }[];
		edges: { from: string; to: string; role: string }[];
	};

	let project = $state<Project | null>(null);
	let items = $state<Artifact[]>([]);
	let error = $state('');
	let query = $state('');
	let kindFilter = $state('');
	let stageFilter = $state('');
	let promoteOpen = $state(false);
	let promoteTarget = $state<Artifact | null>(null);
	let promote = $state({
		stage: 'staging',
		metric: '',
		minimum: '',
		maximum: '',
		eval_run: '',
		min_score: '',
		note: ''
	});
	let promoteError = $state('');
	let promoteBusy = $state(false);
	let registerOpen = $state(false);
	let lineageOpen = $state(false);
	let lineage = $state<Lineage | null>(null);
	let lineageTitle = $state('');
	let aliasTarget = $state<Artifact | null>(null);
	let aliasName = $state('');
	let aliasOpen = $state(false);
	let form = $state({ name: '', kind: 'file', uri: '', run: '', role: 'output' });
	let file = $state<File | null>(null);
	let busy = $state(false);

	const filtered = $derived(
		items.filter((item) => {
			if (kindFilter && item.kind !== kindFilter) return false;
			if (stageFilter && item.stage !== stageFilter) return false;
			const q = query.trim().toLowerCase();
			return !q || `${item.name} ${item.uri} ${item.run_id ?? ''}`.toLowerCase().includes(q);
		})
	);
	const byName = $derived.by(() => {
		const groups = new Map<string, Artifact[]>();
		for (const item of filtered) groups.set(item.name, [...(groups.get(item.name) ?? []), item]);
		return [...groups.entries()];
	});

	async function load() {
		try {
			const { projects } = await api.get<{ projects: Project[] }>('/api/v1/projects');
			project = projects.find((p) => p.slug === page.params.project || p.id === page.params.project) ?? null;
			if (!project) return;
			items = (await api.get<{ artifacts: Artifact[] }>(`/api/v1/projects/${project.id}/artifacts`)).artifacts;
			const focus = page.url.searchParams.get('focus');
			const found = items.find((item) => item.id === focus);
			if (found) await showLineage(found);
		} catch (err) {
			error = apiErrorMessage(err);
		}
	}

	async function showLineage(item: Artifact) {
		if (!project) return;
		lineageTitle = `${item.name} v${item.version}`;
		lineageOpen = true;
		lineage = null;
		try {
			lineage = await api.get<Lineage>(
				`/api/v1/projects/${project.id}/artifacts/${item.id}/lineage?depth=3`
			);
		} catch (err) {
			error = apiErrorMessage(err);
		}
	}

	const label = (id: string) => {
		const node = lineage?.nodes.find((n) => n.id === id);
		if (!node) return id;
		return node.type === 'artifact' ? `${node.label} v${node.version}` : node.label;
	};

	async function uploadChunked(base: string, file: File, mime: string): Promise<boolean> {
		let id = '';
		try {
			const started = await api.post<{ id: string; chunk_size: number }>(`${base}/uploads`, {
				filename: file.name,
				mime,
				size: file.size
			});
			id = started.id;
			const chunk = started.chunk_size || 16 * 1024 * 1024;
			let offset = 0;
			let rewinds = 0;
			while (offset < file.size) {
				const block = file.slice(offset, Math.min(offset + chunk, file.size));
				const res = await fetch(`${base}/uploads/${id}?offset=${offset}`, {
					method: 'PUT',
					credentials: 'same-origin',
					headers: { 'Content-Type': 'application/octet-stream' },
					body: block
				});
				if (res.status === 409 && rewinds < 3) {
					const body = await res.json().catch(() => ({}));
					const received = body?.detail?.received ?? body?.received;
					if (typeof received === 'number' && received >= offset && received <= offset + block.size) {
						rewinds += 1;
						offset = received;
						continue;
					}
				}
				if (!res.ok) {
					const body = await res.json().catch(() => ({}));
					throw new Error(body.detail || `${res.status} ${res.statusText}`);
				}
				offset += block.size;
			}
			await api.post(`${base}/uploads/${id}/finish`, {
				name: form.name,
				kind: form.kind,
				run: form.run,
				role: form.role,
				meta: { mime }
			});
			return true;
		} catch {
			if (id) await fetch(`${base}/uploads/${id}`, {
				method: 'DELETE',
				credentials: 'same-origin'
			}).catch(() => {});
			return false;
		}
	}

	async function submit() {
		if (!project || !form.name.trim()) return;
		busy = true;
		error = '';
		try {
			const base = `/api/v1/projects/${project.id}/artifacts`;
			if (file) {
				const mime = file.type || 'application/octet-stream';
				let direct = false;
				const info = await api.get<{ direct: boolean }>(`${base}/storage`);
				if (info.direct) {
					try {
						const signed = await api.post<{
							uri: string;
							upload: { url: string; method: string; headers: Record<string, string> };
						}>(`${base}/presign`, { filename: file.name, mime });
						const res = await fetch(signed.upload.url, {
							method: signed.upload.method || 'PUT',
							headers: signed.upload.headers,
							body: file
						});
						if (!res.ok) throw new Error(`bucket responded ${res.status}`);
						await api.post(base, {
							name: form.name, kind: form.kind, run: form.run, role: form.role,
							uri: signed.uri, size: file.size, meta: { mime }
						});
						direct = true;
					} catch {
						// A bucket can reject a browser upload through CORS; the
						// proxied path still works for files under the proxy limit.
						direct = false;
					}
				}
				if (!direct) direct = await uploadChunked(base, file, mime);
				if (!direct) {
					const params = new URLSearchParams({
						name: form.name, kind: form.kind, run: form.run, role: form.role
					});
					const res = await fetch(`${base}/upload?${params}`, {
						method: 'POST',
						credentials: 'same-origin',
						headers: { 'Content-Type': mime },
						body: file
					});
					if (!res.ok) {
						const body = await res.json().catch(() => ({}));
						throw new Error(body.detail || `${res.status} ${res.statusText}`);
					}
				}
			} else {
				await api.post(base, form);
			}
			registerOpen = false;
			form = { name: '', kind: 'file', uri: '', run: '', role: 'output' };
			file = null;
			await load();
		} catch (err) {
			error = apiErrorMessage(err);
		} finally {
			busy = false;
		}
	}

	async function remove(item: Artifact) {
		if (!project) return;
		await api.del(`/api/v1/projects/${project.id}/artifacts/${item.id}`);
		items = items.filter((other) => other.id !== item.id);
	}

	async function addAlias() {
		if (!project || !aliasTarget || !aliasName.trim()) return;
		try {
			await api.put(
				`/api/v1/projects/${project.id}/artifacts/${aliasTarget.id}/aliases/${encodeURIComponent(aliasName.trim())}`,
				{}
			);
			aliasTarget = null;
			aliasName = '';
			await load();
		} catch (err) {
			error = apiErrorMessage(err);
		}
	}

	async function dropAlias(item: Artifact, alias: string) {
		if (!project) return;
		try {
			await api.del(
				`/api/v1/projects/${project.id}/artifacts/${item.id}/aliases/${encodeURIComponent(alias)}`
			);
			await load();
		} catch (err) {
			error = apiErrorMessage(err);
		}
	}

	function openPromote(item: Artifact) {
		promoteTarget = item;
		promoteError = '';
		promote = {
			stage: item.stage === 'production' ? 'archived' : 'staging',
			metric: '',
			minimum: '',
			maximum: '',
			eval_run: '',
			min_score: '',
			note: ''
		};
		promoteOpen = true;
	}

	async function submitPromote() {
		if (!project || !promoteTarget) return;
		promoteBusy = true;
		promoteError = '';
		try {
			const number = (value: string, label: string) => {
				if (value.trim() === '') return null;
				const parsed = Number(value);
				if (!Number.isFinite(parsed)) throw new Error(`${label} must be a number`);
				return parsed;
			};
			const minimum = number(promote.minimum, 'Minimum');
			const maximum = number(promote.maximum, 'Maximum');
			const minScore = number(promote.min_score, 'Minimum mean score');
			await api.post(
				`/api/v1/projects/${project.id}/artifacts/${promoteTarget.id}/promote`,
				{
					stage: promote.stage,
					metric: promote.metric.trim(),
					minimum,
					maximum,
					eval_run: promote.eval_run.trim(),
					min_score: minScore,
					note: promote.note.trim()
				}
			);
			promoteOpen = false;
			promoteTarget = null;
			await load();
		} catch (err) {
			promoteError = apiErrorMessage(err);
		} finally {
			promoteBusy = false;
		}
	}

	load();
</script>

<svelte:head><title>Registry · {project?.name ?? 'Project'}</title></svelte:head>

<div class="mx-auto max-w-6xl px-3 py-4 sm:px-6 sm:py-6">
	<header class="flex flex-wrap items-end justify-between gap-3">
		<div>
			<p class="text-xs text-muted-foreground">{project?.name}</p>
			<h1 class="text-xl font-semibold tracking-tight">Registry</h1>
			<p class="mt-1 text-xs text-muted-foreground">
				Versioned inputs and outputs. A run that consumes and produces artifacts fills in the lineage graph.
			</p>
		</div>
		<Button size="sm" onclick={() => (registerOpen = true)}><Upload size={13} /> Register</Button>
	</header>

	{#if error}<p class="mt-4 rounded-md border border-destructive/30 bg-destructive/10 px-3 py-2 text-xs text-destructive">{error}</p>{/if}

	<div class="mt-4 flex flex-wrap items-center gap-2">
		<Input bind:value={query} placeholder="filter by name" class="h-8 w-56" />
		<Select bind:value={kindFilter} class="h-8 w-40">
			<option value="">every kind</option>
			{#each KINDS as kind (kind)}<option value={kind}>{kind}</option>{/each}
		</Select>
		<Select bind:value={stageFilter} class="h-8 w-40">
			<option value="">every stage</option>
			{#each STAGES as stage (stage)}<option value={stage}>{stage}</option>{/each}
		</Select>
		<Badge tone="muted">{filtered.length} versions</Badge>
	</div>

	{#each byName as [name, versions] (name)}
		<Card class="mt-3" title={name} description={`${versions.length} version${versions.length === 1 ? '' : 's'} · latest v${versions[0].version}`} padded={false}>
			<div class="overflow-x-auto">
				<table class="w-full text-left text-xs">
					<thead class="border-b border-border text-[11px] text-muted-foreground">
						<tr>
							<th class="px-4 py-2 font-medium">Version</th>
							<th class="px-3 py-2 font-medium">Aliases</th>
							<th class="px-3 py-2 font-medium">Kind</th>
							<th class="px-3 py-2 font-medium">Stage</th>
							<th class="px-3 py-2 font-medium">Produced by</th>
							<th class="px-3 py-2 font-medium">Used by</th>
							<th class="px-3 py-2 font-medium">URI</th>
							<th class="px-3 py-2 font-medium">Created</th>
							<th class="px-4 py-2"></th>
						</tr>
					</thead>
					<tbody>
						{#each versions as item (item.id)}
							<tr class="border-b border-border/40 last:border-0 hover:bg-muted/40">
								<td class="px-4 py-2 font-mono">v{item.version}</td>
								<td class="px-3 py-2">
									<div class="flex flex-wrap items-center gap-1">
										{#each item.aliases ?? [] as alias (alias)}
											<button
												type="button"
												class="rounded border border-brand/40 bg-brand/10 px-1.5 py-0.5 font-mono text-[10px] text-brand hover:bg-brand/20"
												title={`Remove alias ${alias}`}
												onclick={() => dropAlias(item, alias)}
											>{alias} ×</button>
										{/each}
										<button
											type="button"
											class="rounded px-1 py-0.5 text-muted-foreground hover:text-foreground"
											title="Add an alias"
											onclick={() => { aliasTarget = item; aliasName = ''; aliasOpen = true; }}
										>+</button>
									</div>
								</td>
								<td class="px-3 py-2"><Badge tone="muted">{item.kind}</Badge></td>
								<td class="px-3 py-2">
									{#if item.stage}
										<Badge tone={stageTones[item.stage] ?? 'muted'}>{item.stage}</Badge>
									{:else}
										<span class="text-muted-foreground">—</span>
									{/if}
								</td>
								<td class="px-3 py-2 font-mono text-[11px]">
									{#if item.run_id}
										{@const producer = (item.links ?? []).find((link) => link.role === 'output')}
										<a class="hover:text-brand" href={`/p/${project?.slug}/runs/${item.run_id}`}>{producer?.run_key ?? item.run_id.slice(0, 8)}</a>
									{:else}
										<span class="text-muted-foreground">—</span>
									{/if}
								</td>
								<td class="px-3 py-2 font-mono text-[11px]">
									{#each (item.links ?? []).filter((link) => link.role === 'input') as link (link.run_id)}
										<a class="mr-2 hover:text-brand" href={`/p/${project?.slug}/runs/${link.run_id}`}>{link.run_key ?? link.run_id.slice(0, 8)}</a>
									{:else}
										<span class="text-muted-foreground">—</span>
									{/each}
								</td>
								<td class="max-w-56 truncate px-3 py-2 font-mono text-[10px] text-muted-foreground" title={item.uri}>{item.uri || '—'}</td>
								<td class="px-3 py-2 text-muted-foreground">{ago(item.created_at)}</td>
								<td class="px-4 py-2">
									<div class="flex justify-end gap-1">
										{#if item.uri}
											<a
												class="inline-flex h-7 items-center justify-center rounded-md px-2 text-muted-foreground hover:bg-muted hover:text-foreground"
												href={`/api/v1/projects/${project?.id}/artifacts/${item.id}/download`}
												title="Download"
											><Download size={13} /></a>
										{/if}
										<Button variant="ghost" size="sm" title="Move to a lifecycle stage" onclick={() => openPromote(item)}>Stage</Button>
										<Button variant="ghost" size="icon" title="Lineage" onclick={() => showLineage(item)}><GitBranch size={13} /></Button>
										<Button variant="ghost" size="icon" title="Delete" onclick={() => remove(item)}><Trash2 size={13} /></Button>
									</div>
								</td>
							</tr>
						{/each}
					</tbody>
				</table>
			</div>
		</Card>
	{:else}
		<Card class="mt-3">
			<div class="flex items-center gap-2 py-6 text-xs text-muted-foreground">
				<Package size={15} /> No artifacts yet. Register one, or upload a file from a finished run.
			</div>
		</Card>
	{/each}
</div>

<Dialog bind:open={registerOpen} title="Register an artifact" description="Versions count up per name. Point at a URI, or upload the bytes to this server.">
	<div class="space-y-2">
		<div>
			<Label for="aname">Name</Label>
			<Input id="aname" bind:value={form.name} placeholder="encoder" />
		</div>
		<div class="grid grid-cols-2 gap-2">
			<div>
				<Label for="akind">Kind</Label>
				<Select id="akind" bind:value={form.kind}>
					{#each KINDS as kind (kind)}<option value={kind}>{kind}</option>{/each}
				</Select>
			</div>
			<div>
				<Label for="arole">This run's role</Label>
				<Select id="arole" bind:value={form.role}>
					<option value="output">produced it</option>
					<option value="input">consumed it</option>
				</Select>
			</div>
		</div>
		<div>
			<Label for="arun">Run key or id (optional)</Label>
			<Input id="arun" bind:value={form.run} placeholder="entry12" />
		</div>
		<div>
			<Label for="auri">URI</Label>
			<Input id="auri" bind:value={form.uri} placeholder="s3://bucket/path.pt" />
		</div>
		<div>
			<Label for="afile">Or upload a file</Label>
			<input
				id="afile"
				type="file"
				class="mt-1 block w-full text-xs text-muted-foreground file:mr-2 file:rounded-md file:border file:border-border file:bg-muted file:px-2 file:py-1 file:text-xs"
				onchange={(e) => (file = (e.target as HTMLInputElement).files?.[0] ?? null)}
			/>
		</div>
	</div>
	<footer class="mt-4 flex justify-end gap-2">
		<Button variant="ghost" onclick={() => (registerOpen = false)}>Cancel</Button>
		<Button onclick={submit} disabled={busy || !form.name.trim()}>{busy ? 'Saving…' : 'Register'}</Button>
	</footer>
</Dialog>

<Dialog
	bind:open={promoteOpen}
	title={promoteTarget ? `Stage ${promoteTarget.name} v${promoteTarget.version}` : 'Stage'}
	description="Candidate, staging, production or archived. A gate reads the producing run's summary metric or a finished eval run; a failed gate leaves the stage unchanged."
>
	<div class="space-y-2">
		<div class="grid grid-cols-2 gap-2">
			<div>
				<Label for="pstage">Stage</Label>
				<Select id="pstage" bind:value={promote.stage}>
					{#each STAGES as stage (stage)}<option value={stage}>{stage}</option>{/each}
				</Select>
			</div>
			<div>
				<Label for="pmetric">Gate metric (optional)</Label>
				<Input id="pmetric" bind:value={promote.metric} placeholder="best_q" />
			</div>
			<div>
				<Label for="pmin">Minimum</Label>
				<Input id="pmin" type="number" bind:value={promote.minimum} placeholder="≥" />
			</div>
			<div>
				<Label for="pmax">Maximum</Label>
				<Input id="pmax" type="number" bind:value={promote.maximum} placeholder="≤" />
			</div>
			<div>
				<Label for="peval">Eval run id (optional)</Label>
				<Input id="peval" bind:value={promote.eval_run} placeholder="mean score gate" />
			</div>
			<div>
				<Label for="pscore">Minimum mean score</Label>
				<Input id="pscore" type="number" bind:value={promote.min_score} placeholder="≥" />
			</div>
		</div>
		<div>
			<Label for="pnote">Note</Label>
			<Input id="pnote" bind:value={promote.note} placeholder="why this version moves" />
		</div>
		{#if promoteError}<p class="text-xs text-destructive">{promoteError}</p>{/if}
	</div>
	<footer class="mt-4 flex justify-end gap-2">
		<Button variant="ghost" onclick={() => (promoteOpen = false)}>Cancel</Button>
		<Button onclick={submitPromote} disabled={promoteBusy}>
			{promoteBusy ? 'Checking…' : 'Set stage'}
		</Button>
	</footer>
</Dialog>

<Dialog
	bind:open={aliasOpen}
	title={aliasTarget ? `Alias ${aliasTarget.name} v${aliasTarget.version}` : 'Alias'}
	description="An alias follows one version, like best or prod. Setting it again on another version moves the label."
>
	<div>
		<Label for="aliasname">Alias</Label>
		<Input id="aliasname" bind:value={aliasName} placeholder="best" />
	</div>
	<footer class="mt-4 flex justify-end gap-2">
		<Button variant="ghost" onclick={() => (aliasOpen = false)}>Cancel</Button>
		<Button onclick={addAlias} disabled={!aliasName.trim()}>Set alias</Button>
	</footer>
</Dialog>

<Dialog bind:open={lineageOpen} title={`Lineage · ${lineageTitle}`} description="Runs point at what they produced; inputs point into the run that consumed them." wide>
	{#if lineage}
		<div class="grid gap-4 sm:grid-cols-2">
			<div>
				<p class="mb-1.5 text-[10px] font-semibold uppercase tracking-wide text-muted-foreground">Nodes</p>
				<div class="max-h-72 space-y-0.5 overflow-y-auto">
					{#each lineage.nodes as node (node.id)}
						<div class="flex items-center gap-2 rounded px-1 py-1 text-xs">
							<span class="h-1.5 w-1.5 rounded-full" class:bg-brand={node.type === 'artifact'} class:bg-success={node.type === 'run'}></span>
							<span class="truncate font-mono">{node.type === 'artifact' ? `${node.label} v${node.version}` : node.label}</span>
							<span class="ml-auto text-[10px] text-muted-foreground">{node.type === 'run' ? node.state : node.kind}</span>
						</div>
					{/each}
				</div>
			</div>
			<div>
				<p class="mb-1.5 text-[10px] font-semibold uppercase tracking-wide text-muted-foreground">Edges</p>
				<div class="max-h-72 space-y-0.5 overflow-y-auto font-mono text-[11px]">
					{#each lineage.edges as edge (edge.from + edge.to + edge.role)}
						<p class="truncate rounded px-1 py-0.5 hover:bg-muted/40">
							{label(edge.from)} <span class="text-muted-foreground">→</span> {label(edge.to)}
							<span class="text-[10px] text-muted-foreground"> ({edge.role})</span>
						</p>
					{:else}
						<p class="px-1 text-muted-foreground">No links recorded.</p>
					{/each}
				</div>
			</div>
		</div>
	{:else}
		<p class="text-xs text-muted-foreground">Walking the graph…</p>
	{/if}
</Dialog>