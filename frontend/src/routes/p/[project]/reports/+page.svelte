<script lang="ts">
	import { page } from '$app/state';
	import { api, apiErrorMessage } from '#lib/api';
	import Badge from '#lib/components/ui/badge.svelte';
	import Button from '#lib/components/ui/button.svelte';
	import Card from '#lib/components/ui/card.svelte';
	import Dialog from '#lib/components/ui/dialog.svelte';
	import Input from '#lib/components/ui/input.svelte';
	import Label from '#lib/components/ui/label.svelte';
	import type { LayoutDoc, Project, Run } from '#lib/types';
	import { ago } from '#lib/format';
	import { ChevronRight, FileText, Plus } from 'lucide-svelte';

	type Report = {
		id: string;
		name: string;
		title: string;
		version: number;
		published: boolean;
		share_expires_at?: number | null;
		created_at: number;
		updated_at: number;
		doc: { runs?: string[]; panels?: unknown[]; notes?: string };
	};

	let project = $state<Project | null>(null);
	let reports = $state<Report[]>([]);
	let runs = $state<Run[]>([]);
	let error = $state('');
	let open = $state(false);
	let form = $state({ name: '', title: '', notes: '', runs: [] as string[] });
	let busy = $state(false);

	async function load() {
		try {
			const { projects } = await api.get<{ projects: Project[] }>('/api/v1/projects');
			project = projects.find((p) => p.slug === page.params.project || p.id === page.params.project) ?? null;
			if (!project) return;
			[reports, runs] = await Promise.all([
				api.get<{ reports: Report[] }>(`/api/v1/projects/${project.id}/reports`).then((r) => r.reports),
				api.get<{ runs: Run[] }>(`/api/v1/projects/${project.id}/runs`).then((r) => r.runs)
			]);
		} catch (err) {
			error = apiErrorMessage(err);
		}
	}

	async function create() {
		if (!project || !form.name.trim()) return;
		busy = true;
		error = '';
		try {
			const layout = await api.get<{ doc: LayoutDoc }>(`/api/v1/projects/${project.id}/layouts/default`);
			const chosen = form.runs.length ? form.runs : runs.slice(0, 4).map((run) => run.id);
			const created = await api.post<Report>(`/api/v1/projects/${project.id}/reports`, {
				name: form.name,
				title: form.title || form.name,
				doc: { runs: chosen, panels: layout.doc.panels ?? [], notes: form.notes }
			});
			open = false;
			location.href = `/p/${project.slug}/reports/${created.id}`;
		} catch (err) {
			error = apiErrorMessage(err);
		} finally {
			busy = false;
		}
	}

	load();
</script>

<svelte:head><title>Reports · {project?.name ?? 'Project'}</title></svelte:head>

<div class="mx-auto max-w-5xl px-3 py-4 sm:px-6 sm:py-6">
	<header class="flex flex-wrap items-end justify-between gap-3">
		<div>
			<p class="text-xs text-muted-foreground">{project?.name}</p>
			<h1 class="text-xl font-semibold tracking-tight">Reports</h1>
			<p class="mt-1 text-xs text-muted-foreground">
				A report freezes the numbers it was signed off with. Publishing hands out a link that shows that snapshot.
			</p>
		</div>
		<Button size="sm" onclick={() => (open = true)}><Plus size={13} /> New report</Button>
	</header>

	{#if error}<p class="mt-4 rounded-md border border-destructive/30 bg-destructive/10 px-3 py-2 text-xs text-destructive">{error}</p>{/if}

	<Card class="mt-4" padded={false}>
		<div class="divide-y divide-border/40">
			{#each reports as report (report.id)}
				<a class="flex items-center gap-3 px-4 py-3 hover:bg-muted/40" href={`/p/${project?.slug}/reports/${report.id}`}>
					<FileText size={15} class="shrink-0 text-muted-foreground" />
					<div class="min-w-0 flex-1">
						<p class="truncate text-sm font-medium">{report.title || report.name}</p>
						<p class="truncate text-[11px] text-muted-foreground">
							{report.name} · v{report.version} · {report.doc?.runs?.length ?? 0} run{(report.doc?.runs?.length ?? 0) === 1 ? '' : 's'} · updated {ago(report.updated_at)}
						</p>
					</div>
					{#if report.published}
						<Badge tone="success">published</Badge>
					{:else}
						<Badge tone="muted">draft</Badge>
					{/if}
					<ChevronRight size={14} class="text-muted-foreground" />
				</a>
			{:else}
				<p class="px-4 py-8 text-center text-xs text-muted-foreground">
					No reports yet. Create one from the current dashboard layout.
				</p>
			{/each}
		</div>
	</Card>
</div>

<Dialog bind:open={open} title="New report" description="The report starts from this project's dashboard layout. Pick the runs whose numbers it should freeze." wide>
	<div class="space-y-2">
		<div class="grid gap-2 sm:grid-cols-2">
			<div>
				<Label for="rname">Name</Label>
				<Input id="rname" bind:value={form.name} placeholder="week-12" />
			</div>
			<div>
				<Label for="rtitle">Title</Label>
				<Input id="rtitle" bind:value={form.title} placeholder="Week 12 sign-off" />
			</div>
		</div>
		<div>
			<Label for="rnotes">Notes</Label>
			<textarea
				id="rnotes"
				class="mt-1 block h-20 w-full rounded-md border border-border bg-background px-2 py-1.5 text-xs"
				bind:value={form.notes}
				placeholder="What changed this week, what this report shows."
			></textarea>
		</div>
		<div>
			<p class="text-xs font-medium">Runs</p>
			<div class="mt-1 max-h-56 space-y-0.5 overflow-y-auto rounded-md border border-border p-1.5">
				{#each runs as run (run.id)}
					<label class="flex cursor-pointer items-center gap-2 rounded px-1 py-1 text-xs hover:bg-muted/50">
						<input
							type="checkbox"
							class="accent-brand"
							checked={form.runs.includes(run.id)}
							onchange={() => {
								form.runs = form.runs.includes(run.id)
									? form.runs.filter((id) => id !== run.id)
									: [...form.runs, run.id];
							}}
						/>
						<span class="min-w-0 flex-1 truncate font-mono">{run.key}</span>
						<span class="text-[10px] text-muted-foreground">{run.state}</span>
					</label>
				{:else}
					<p class="px-1 py-2 text-[11px] text-muted-foreground">No runs yet.</p>
				{/each}
			</div>
			<p class="mt-1 text-[10px] text-muted-foreground">Empty means the four most recent runs.</p>
		</div>
	</div>
	<footer class="mt-4 flex justify-end gap-2">
		<Button variant="ghost" onclick={() => (open = false)}>Cancel</Button>
		<Button onclick={create} disabled={busy || !form.name.trim()}>{busy ? 'Creating…' : 'Create'}</Button>
	</footer>
</Dialog>