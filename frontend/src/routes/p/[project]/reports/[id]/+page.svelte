<script lang="ts">
	import { page } from '$app/state';
	import { api, apiErrorMessage } from '#lib/api';
	import PanelView from '#lib/panels/PanelView.svelte';
	import Badge from '#lib/components/ui/badge.svelte';
	import Button from '#lib/components/ui/button.svelte';
	import Card from '#lib/components/ui/card.svelte';
	import Dialog from '#lib/components/ui/dialog.svelte';
	import Input from '#lib/components/ui/input.svelte';
	import Label from '#lib/components/ui/label.svelte';
	import type { Panel, Project, Run } from '#lib/types';
	import { copyText } from '#lib/clipboard';
	import { ArrowLeft, Check, Copy, Download, Globe, Link2, Trash2 } from 'lucide-svelte';

	type Snapshot = {
		runs: (Run & { series: Record<string, [number, number | null][]>; tables: Record<string, any>; media: Record<string, any[]> })[];
	};

	type Report = {
		id: string;
		name: string;
		title: string;
		version: number;
		published: boolean;
		share_expires_at?: number | null;
		doc: {
			runs?: string[];
			panels?: Panel[];
			notes?: string;
			data?: Snapshot;
			published_at?: number;
		};
	};

	let project = $state<Project | null>(null);
	let report = $state<Report | null>(null);
	let preview = $state<Snapshot | null>(null);
	let error = $state('');
	let title = $state('');
	let notes = $state('');
	let saveState = $state<'idle' | 'saving' | 'saved'>('idle');
	let publishOpen = $state(false);
	let expires = $state('');
	let link = $state('');
	let copied = $state(false);

	const panels = $derived(report?.doc.panels ?? []);
	const snapRuns = $derived(preview?.runs ?? []);
	const primary = $derived(snapRuns[0] ?? null);
	const multi = $derived(
		snapRuns.map((run) => ({ name: run.key, color: run.color, series: run.series }))
	);

	async function load() {
		try {
			const { projects } = await api.get<{ projects: Project[] }>('/api/v1/projects');
			project = projects.find((p) => p.slug === page.params.project || p.id === page.params.project) ?? null;
			if (!project) return;
			report = await api.get<Report>(`/api/v1/projects/${project.id}/reports/${page.params.id}`);
			title = report.title;
			notes = report.doc.notes ?? '';
			preview = (await api.get<{ doc: Report['doc'] }>(
				`/api/v1/projects/${project.id}/reports/${report.id}/preview`
			)).doc.data ?? null;
		} catch (err) {
			error = apiErrorMessage(err);
		}
	}

	async function refreshPreview() {
		if (!project || !report) return;
		try {
			preview = (await api.get<{ doc: Report['doc'] }>(
				`/api/v1/projects/${project.id}/reports/${report.id}/preview`
			)).doc.data ?? null;
		} catch (err) {
			error = apiErrorMessage(err);
		}
	}

	async function save() {
		if (!project || !report) return;
		saveState = 'saving';
		try {
			report = await api.put<Report>(`/api/v1/projects/${project.id}/reports/${report.id}`, {
				name: report.name,
				title,
				doc: { ...report.doc, notes }
			});
			saveState = 'saved';
			setTimeout(() => (saveState = 'idle'), 1500);
		} catch (err) {
			error = apiErrorMessage(err);
			saveState = 'idle';
		}
	}

	async function publish() {
		if (!project || !report) return;
		try {
			const out = await api.post<{ token: string; path: string }>(
				`/api/v1/projects/${project.id}/reports/${report.id}/publish`,
				{ expires_days: expires ? Number(expires) : null }
			);
			link = `${location.origin}${out.path}`;
			report = await api.get<Report>(`/api/v1/projects/${project.id}/reports/${report.id}`);
		} catch (err) {
			error = apiErrorMessage(err);
		}
	}

	async function unpublish() {
		if (!project || !report) return;
		await api.post(`/api/v1/projects/${project.id}/reports/${report.id}/unpublish`);
		link = '';
		report = await api.get<Report>(`/api/v1/projects/${project.id}/reports/${report.id}`);
	}

	async function copy() {
		await copyText(link);
		copied = true;
		setTimeout(() => (copied = false), 1500);
	}

	async function remove() {
		if (!project || !report) return;
		if (!confirm(`Delete ${report.title || report.name}?`)) return;
		await api.del(`/api/v1/projects/${project.id}/reports/${report.id}`);
		location.href = `/p/${project.slug}/reports`;
	}

	load();
</script>

<svelte:head><title>{report?.title || 'Report'} · {project?.name ?? ''}</title></svelte:head>

<div class="mx-auto max-w-[1500px] px-3 py-4 sm:px-6 sm:py-6">
	<a href={`/p/${project?.slug}/reports`} class="inline-flex items-center gap-1 text-xs text-muted-foreground hover:text-foreground">
		<ArrowLeft size={13} /> All reports
	</a>

	{#if error}
		<p class="mt-4 rounded-md border border-destructive/30 bg-destructive/10 px-3 py-2 text-xs text-destructive">{error}</p>
	{/if}

	{#if report}
		<header class="mt-3 flex flex-wrap items-start justify-between gap-3">
			<div class="min-w-0 flex-1">
				<div class="flex items-center gap-2">
					<Input class="max-w-md text-base font-semibold" bind:value={title} />
					{#if report.published}
						<Badge tone="success"><Globe size={11} class="mr-1" /> published</Badge>
					{:else}
						<Badge tone="muted">draft</Badge>
					{/if}
					<span class="text-[10px] text-muted-foreground">v{report.version}</span>
				</div>
				<p class="mt-1 text-[11px] text-muted-foreground">
					{report.name} · {report.doc.runs?.length ?? 0} run{(report.doc.runs?.length ?? 0) === 1 ? '' : 's'}
					{#if report.doc.published_at}· last published {new Date(report.doc.published_at * 1000).toLocaleString()}{/if}
				</p>
			</div>
			<div class="flex flex-wrap items-center gap-2">
				<Button variant="outline" size="sm" onclick={refreshPreview}>Refresh data</Button>
				<Button variant="outline" size="sm" onclick={save}>
					{saveState === 'saving' ? 'Saving…' : saveState === 'saved' ? 'Saved' : 'Save'}
				</Button>
				<Button variant="outline" size="sm" onclick={() => { publishOpen = true; link = ''; }}>
					<Link2 size={13} /> Share
				</Button>
				<Button
					variant="outline"
					size="sm"
					title="Download a standalone HTML snapshot; print it to get a PDF"
					onclick={() => {
						if (project && report)
							location.href = `/api/v1/projects/${project.id}/reports/${report.id}/export`;
					}}
				>
					<Download size={13} /> Export
				</Button>
				<Button variant="ghost" size="icon" title="Delete" onclick={remove}><Trash2 size={14} /></Button>
			</div>
		</header>

		<div class="mt-4">
			<Label for="notes">Notes</Label>
			<textarea
				id="notes"
				class="mt-1 block h-20 w-full rounded-md border border-border bg-background px-2.5 py-2 text-xs"
				bind:value={notes}
				onchange={save}
				placeholder="What this report covers."
			></textarea>
		</div>

		{#if panels.length}
			<div class="mt-4 grid grid-cols-12 gap-3">
				{#each [...panels].sort((a, b) => (a.y - b.y) || (a.x - b.x)) as panel (panel.id)}
					<PanelView
						{panel}
						series={primary?.series ?? {}}
						tables={primary?.tables ?? {}}
						runs={snapRuns}
						run={primary}
						logs=""
						media={primary?.media ?? {}}
						alerts={[]}
						{multi}
					/>
				{/each}
			</div>
		{:else}
			<Card class="mt-4"><p class="text-xs text-muted-foreground">This report has no panels yet.</p></Card>
		{/if}
	{:else if !error}
		<p class="mt-4 text-sm text-muted-foreground">Loading report…</p>
	{/if}
</div>

<Dialog bind:open={publishOpen} title="Share this report" description="Publishing freezes the current numbers into the document and creates a read-only link. Publishing again replaces the old link.">
	<div class="space-y-2">
		<div>
			<Label for="expires">Link lifetime in days (empty means until revoked)</Label>
			<Input id="expires" bind:value={expires} placeholder="30" />
		</div>
		{#if link}
			<div class="flex items-center gap-2">
				<input readonly value={link} class="h-8 min-w-0 flex-1 rounded-md border border-border bg-muted/40 px-2 font-mono text-[11px]" />
				<Button variant="outline" size="sm" onclick={copy}>
					{#if copied}<Check size={13} /> Copied{:else}<Copy size={13} /> Copy{/if}
				</Button>
			</div>
			<a class="text-[11px] text-brand underline" href={link} target="_blank" rel="noreferrer">Open the share page</a>
		{/if}
		{#if report?.published}
			<p class="text-[11px] text-muted-foreground">
				This report is published. Publishing again revokes the current link.
			</p>
		{/if}
	</div>
	<footer class="mt-4 flex justify-between gap-2">
		{#if report?.published}
			<Button variant="ghost" onclick={unpublish}>Unpublish</Button>
		{:else}
			<span></span>
		{/if}
		<div class="flex gap-2">
			<Button variant="ghost" onclick={() => (publishOpen = false)}>Close</Button>
			<Button onclick={publish}>{link ? 'Publish again' : 'Publish'}</Button>
		</div>
	</footer>
</Dialog>