<script lang="ts">
	import { page } from '$app/state';
	import { api, apiErrorMessage } from '#lib/api';
	import Badge from '#lib/components/ui/badge.svelte';
	import Button from '#lib/components/ui/button.svelte';
	import Card from '#lib/components/ui/card.svelte';
	import type { Project, Run } from '#lib/types';
	import { ago, fmt } from '#lib/format';
	import { ChevronRight } from 'lucide-svelte';

	let project = $state<Project | null>(null);
	let runs = $state<Run[]>([]);
	let error = $state('');

	function summaryOf(r: Run) {
		if (typeof r.summary === 'string') {
			try {
				return JSON.parse(r.summary || '{}');
			} catch {
				return {};
			}
		}
		return r.summary ?? {};
	}

	function tone(state: string) {
		return state === 'done' || state === 'finished' || state === 'complete'
			? 'success'
			: state === 'running' || state === 'partial' || state === 'queued'
				? 'warning'
				: state === 'failed' || state === 'error'
					? 'danger'
					: 'muted';
	}

	// The table shows whatever the runs actually publish instead of a fixed
	// SPICE column set, so a project with other summary fields is readable.
	const summaryKeys = $derived.by(() => {
		const counts = new Map<string, number>();
		for (const run of runs) {
			for (const key of Object.keys(summaryOf(run))) {
				if (key === 'state' || key === 'status') continue;
				counts.set(key, (counts.get(key) ?? 0) + 1);
			}
		}
		return [...counts.entries()]
			.sort((a, b) => b[1] - a[1])
			.slice(0, 5)
			.map(([key]) => key);
	});

	const label = (key: string) =>
		key
			.replace(/[_\-.]+/g, ' ')
			.replace(/\b\w/g, (char) => char.toUpperCase());

	$effect(() => {
		const slug = page.params.project;
		(async () => {
			try {
				const { projects } = await api.get<{ projects: Project[] }>('/api/v1/projects');
				project = projects.find((p) => p.slug === slug || p.id === slug) ?? null;
				if (!project) return;
				runs = (await api.get<{ runs: Run[] }>(`/api/v1/projects/${project.id}/runs`)).runs;
			} catch (err) {
				error = apiErrorMessage(err);
			}
		})();
	});
</script>

<svelte:head><title>Runs · {project?.name ?? 'Project'}</title></svelte:head>

<div class="mx-auto max-w-6xl px-3 py-4 sm:px-6 sm:py-6">
	<header class="flex items-end justify-between gap-3">
		<div>
			<p class="text-xs text-muted-foreground">{project?.name}</p>
			<h1 class="text-xl font-semibold tracking-tight">Runs</h1>
		</div>
		<div class="flex items-center gap-2">
			<Badge tone="muted">{runs.length} total</Badge>
			<Button variant="outline" size="sm" href={`/p/${project?.slug}/compare`}>Compare</Button>
		</div>
	</header>

	{#if error}<p class="mt-4 text-xs text-destructive">{error}</p>{/if}

	<Card class="mt-4" padded={false}>
		<div class="overflow-x-auto">
			<table class="w-full text-left text-xs">
				<thead class="border-b border-border text-[11px] text-muted-foreground">
					<tr>
						<th class="px-4 py-2.5 font-medium">Run</th>
						<th class="px-3 py-2.5 font-medium">State</th>
						{#each summaryKeys as key (key)}
							<th class="px-3 py-2.5 font-medium">{label(key)}</th>
						{/each}
						<th class="px-3 py-2.5 font-medium">Updated</th>
						<th class="px-4 py-2.5"></th>
					</tr>
				</thead>
				<tbody>
					{#each runs as run (run.id)}
						{@const s = summaryOf(run)}
						<tr class="border-b border-border/40 last:border-0 hover:bg-muted/40">
							<td class="px-4 py-2.5">
								<a class="font-mono text-xs hover:text-brand" href={`/p/${project?.slug}/runs/${run.id}`}>{run.key}</a>
								{#if run.name && run.name.toLowerCase() !== run.key.toLowerCase()}
									<p class="text-[10px] text-muted-foreground">{run.name}</p>
								{/if}
							</td>
							<td class="px-3 py-2.5"><Badge tone={tone(run.state)}>{run.state}</Badge></td>
							{#each summaryKeys as key (key)}
								<td class="px-3 py-2.5 tabular-nums">{fmt(s[key])}</td>
							{/each}
							<td class="px-3 py-2.5 text-muted-foreground">{ago(run.updated_at)}</td>
							<td class="px-4 py-2.5 text-right">
								<Button variant="ghost" size="icon" href={`/p/${project?.slug}/runs/${run.id}`}><ChevronRight size={14} /></Button>
							</td>
						</tr>
					{:else}
						<tr><td class="px-4 py-8 text-center text-muted-foreground" colspan={5 + summaryKeys.length}>No runs yet.</td></tr>
					{/each}
				</tbody>
			</table>
		</div>
	</Card>
</div>