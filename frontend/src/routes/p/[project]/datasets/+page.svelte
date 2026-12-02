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
	import type { Dataset, Project } from '#lib/types';
	import { ago, fmt } from '#lib/format';
	import { Database, GitCompare, Plus, Trash2 } from 'lucide-svelte';

	let project = $state<Project | null>(null);
	let datasets = $state<Dataset[]>([]);
	let selected = $state<Dataset | null>(null);
	let error = $state('');
	let newOpen = $state(false);
	let newName = $state('');
	let newDescription = $state('');
	let versionOpen = $state(false);
	let manifestText = $state('');
	let note = $state('');
	let diffFrom = $state('');
	let diffTo = $state('');
	let diff = $state<any>(null);
	let busy = $state(false);

	async function load() {
		try {
			const { projects } = await api.get<{ projects: Project[] }>('/api/v1/projects');
			project = projects.find((p) => p.slug === page.params.project || p.id === page.params.project) ?? null;
			if (!project) return;
			datasets = (await api.get<{ datasets: Dataset[] }>(`/api/v1/projects/${project.id}/datasets`)).datasets;
			if (selected) await pick(selected.id);
		} catch (err) {
			error = apiErrorMessage(err);
		}
	}

	async function pick(id: string) {
		if (!project) return;
		selected = await api.get<Dataset>(`/api/v1/projects/${project.id}/datasets/${id}`);
		diff = null;
		const versions = selected.versions ?? [];
		diffFrom = versions[1]?.version?.toString() ?? '';
		diffTo = versions[0]?.version?.toString() ?? '';
	}

	async function create() {
		if (!project || !newName.trim()) return;
		busy = true;
		try {
			await api.post(`/api/v1/projects/${project.id}/datasets`, {
				name: newName.trim(), description: newDescription
			});
			newOpen = false;
			newName = '';
			newDescription = '';
			await load();
		} catch (err) {
			error = apiErrorMessage(err);
		} finally {
			busy = false;
		}
	}

	async function addVersion() {
		if (!project || !selected) return;
		busy = true;
		error = '';
		try {
			const manifest = JSON.parse(manifestText || '[]');
			await api.post(`/api/v1/projects/${project.id}/datasets/${selected.id}/versions`, {
				manifest, note
			});
			versionOpen = false;
			manifestText = '';
			note = '';
			await load();
			await pick(selected.id);
		} catch (err) {
			error = apiErrorMessage(err);
		} finally {
			busy = false;
		}
	}

	async function runDiff() {
		if (!project || !selected || !diffFrom || !diffTo) return;
		try {
			diff = await api.get(
				`/api/v1/projects/${project.id}/datasets/${selected.id}/diff?old=${diffFrom}&new=${diffTo}`
			);
		} catch (err) {
			error = apiErrorMessage(err);
		}
	}

	async function remove(item: Dataset) {
		if (!project || !confirm(`Delete dataset ${item.name}?`)) return;
		await api.del(`/api/v1/projects/${project.id}/datasets/${item.id}`);
		if (selected?.id === item.id) selected = null;
		await load();
	}

	load();
</script>

<svelte:head><title>Datasets · {project?.name ?? 'Project'}</title></svelte:head>

<div class="mx-auto max-w-6xl px-3 py-4 sm:px-6 sm:py-6">
	<header class="flex flex-wrap items-end justify-between gap-3">
		<div>
			<p class="text-xs text-muted-foreground">{project?.name}</p>
			<h1 class="text-xl font-semibold tracking-tight">Datasets</h1>
			<p class="mt-1 text-xs text-muted-foreground">
				A dataset is a name plus exact file manifests. Versions dedupe by contents, and a diff is computed without reading any file.
			</p>
		</div>
		<Button size="sm" onclick={() => (newOpen = true)}><Plus size={13} /> New dataset</Button>
	</header>

	{#if error}<p class="mt-4 rounded-md border border-destructive/30 bg-destructive/10 px-3 py-2 text-xs text-destructive">{error}</p>{/if}

	<div class="mt-4 grid gap-3 lg:grid-cols-[300px_1fr]">
		<Card title="Datasets" description={`${datasets.length} total`} padded={false}>
			<div class="max-h-96 divide-y divide-border/40 overflow-y-auto">
				{#each datasets as item (item.id)}
					<button
						type="button"
						class="flex w-full items-center gap-2 px-3 py-2.5 text-left text-xs hover:bg-muted/50"
						class:bg-muted={selected?.id === item.id}
						onclick={() => pick(item.id)}
					>
						<Database size={13} class="shrink-0 text-muted-foreground" />
						<span class="min-w-0 flex-1">
							<span class="block truncate font-medium">{item.name}</span>
							<span class="block text-[10px] text-muted-foreground">
								{item.n_versions} version{item.n_versions === 1 ? '' : 's'}{item.latest ? ` · latest v${item.latest.version}` : ''}
							</span>
						</span>
					</button>
				{:else}
					<p class="px-3 py-6 text-center text-[11px] text-muted-foreground">No datasets yet.</p>
				{/each}
			</div>
		</Card>

		<div class="min-w-0 space-y-3">
			{#if selected}
				<Card title={selected.name} description={selected.description || 'No description'} padded={false}>
					<div class="flex items-center justify-between border-b border-border px-4 py-2">
						<span class="text-[11px] text-muted-foreground">{(selected.versions ?? []).length} versions</span>
						<div class="flex gap-2">
							<Button variant="outline" size="sm" onclick={() => (versionOpen = true)}><Plus size={12} /> Version</Button>
							<Button variant="ghost" size="icon" title="Delete dataset" onclick={() => remove(selected!)}><Trash2 size={13} /></Button>
						</div>
					</div>
					<div class="overflow-x-auto">
						<table class="w-full text-left text-xs">
							<thead class="border-b border-border text-[11px] text-muted-foreground">
								<tr>
									<th class="px-4 py-2 font-medium">Version</th>
									<th class="px-3 py-2 font-medium">Files</th>
									<th class="px-3 py-2 font-medium">Size</th>
									<th class="px-3 py-2 font-medium">Digest</th>
									<th class="px-3 py-2 font-medium">Note</th>
									<th class="px-3 py-2 font-medium">Created</th>
								</tr>
							</thead>
							<tbody>
								{#each selected.versions ?? [] as version (version.id)}
									<tr class="border-b border-border/40 last:border-0">
										<td class="px-4 py-2 font-mono">v{version.version}</td>
										<td class="px-3 py-2 tabular-nums">{fmt(version.n_files)}</td>
										<td class="px-3 py-2 tabular-nums">{fmt(version.size)} B</td>
										<td class="px-3 py-2 font-mono text-[10px] text-muted-foreground">{version.digest.slice(0, 12)}</td>
										<td class="px-3 py-2 text-muted-foreground">{version.note || '—'}</td>
										<td class="px-3 py-2 text-muted-foreground">{ago(version.created_at)}</td>
									</tr>
								{:else}
									<tr><td colspan="6" class="px-4 py-6 text-muted-foreground">No versions yet. Add one from a run's manifest.</td></tr>
								{/each}
							</tbody>
						</table>
					</div>
				</Card>

				{#if (selected.versions ?? []).length > 1}
					<Card title="Diff" description="Exact path-level difference between two versions.">
						<div class="flex flex-wrap items-end gap-2">
							<div class="w-32">
								<Label for="df">From</Label>
								<Select id="df" bind:value={diffFrom} class="h-8">
									{#each selected.versions ?? [] as version (version.id)}
										<option value={String(version.version)}>v{version.version}</option>
									{/each}
								</Select>
							</div>
							<div class="w-32">
								<Label for="dt">To</Label>
								<Select id="dt" bind:value={diffTo} class="h-8">
									{#each selected.versions ?? [] as version (version.id)}
										<option value={String(version.version)}>v{version.version}</option>
									{/each}
								</Select>
							</div>
							<Button variant="outline" size="sm" onclick={runDiff}><GitCompare size={13} /> Compare</Button>
						</div>
						{#if diff}
							<div class="mt-3 flex gap-2 text-[11px]">
								<Badge tone="success">+{diff.counts.added} added</Badge>
								<Badge tone="danger">−{diff.counts.removed} removed</Badge>
								<Badge tone="warning">~{diff.counts.changed} changed</Badge>
							</div>
							<div class="mt-2 max-h-64 overflow-y-auto font-mono text-[11px]">
								{#each diff.added as row (row.path)}
									<p class="truncate px-1 py-0.5 text-success">+ {row.path}</p>
								{/each}
								{#each diff.removed as row (row.path)}
									<p class="truncate px-1 py-0.5 text-destructive">− {row.path}</p>
								{/each}
								{#each diff.changed as row (row.path)}
									<p class="truncate px-1 py-0.5 text-warning">~ {row.path}</p>
								{/each}
							</div>
						{/if}
					</Card>
				{/if}
			{:else}
				<Card>
					<p class="py-8 text-center text-xs text-muted-foreground">Pick a dataset to see its versions.</p>
				</Card>
			{/if}
		</div>
	</div>
</div>

<Dialog bind:open={newOpen} title="New dataset" description="A name is enough; versions arrive with their manifests.">
	<div class="space-y-2">
		<div>
			<Label for="dname">Name</Label>
			<Input id="dname" bind:value={newName} placeholder="pretrain-corpus" />
		</div>
		<div>
			<Label for="ddesc">Description</Label>
			<Input id="ddesc" bind:value={newDescription} placeholder="What this data is." />
		</div>
	</div>
	<footer class="mt-4 flex justify-end gap-2">
		<Button variant="ghost" onclick={() => (newOpen = false)}>Cancel</Button>
		<Button onclick={create} disabled={busy || !newName.trim()}>Create</Button>
	</footer>
</Dialog>

<Dialog bind:open={versionOpen} title="Add a version" description="Paste a JSON list of path, sha256 and size rows. Identical contents return the existing version." wide>
	<div class="space-y-2">
		<div>
			<Label for="mtext">Manifest</Label>
			<textarea
				id="mtext"
				class="mt-1 block h-48 w-full rounded-md border border-border bg-background px-2 py-1.5 font-mono text-[11px]"
				bind:value={manifestText}
				placeholder="Paste the manifest rows here"
			></textarea>
		</div>
		<div>
			<Label for="mnote">Note</Label>
			<Input id="mnote" bind:value={note} placeholder="What changed in this version" />
		</div>
	</div>
	<footer class="mt-4 flex justify-end gap-2">
		<Button variant="ghost" onclick={() => (versionOpen = false)}>Cancel</Button>
		<Button onclick={addVersion} disabled={busy}>Add version</Button>
	</footer>
</Dialog>