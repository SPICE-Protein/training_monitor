<script lang="ts">
	import { goto } from '$app/navigation';
	import { api } from '#lib/api';
	import type { Project, Run } from '#lib/types';
	import {
		Activity, BrainCircuit, Database, FileText, Folder, GitBranch, Kanban,
		LayoutDashboard, LineChart, Maximize2, Package, Search, Settings2, SlidersHorizontal, Workflow
	} from 'lucide-svelte';

	let {
		open = $bindable(false),
		projects = [],
		currentProject = null
	}: {
		open: boolean;
		projects: Project[];
		currentProject: Project | null;
	} = $props();

	let query = $state('');
	let runs = $state<Run[]>([]);
	let loadedProjectId = $state('');
	let activeIndex = $state(0);
	let inputEl = $state<HTMLInputElement | null>(null);

	type CommandItem = {
		id: string;
		group: string;
		label: string;
		hint?: string;
		href: string;
		icon: any;
	};

	$effect(() => {
		if (!open) return;
		query = '';
		activeIndex = 0;
		setTimeout(() => inputEl?.focus(), 10);
		if (currentProject && loadedProjectId !== currentProject.id) {
			loadedProjectId = currentProject.id;
			api.get<{ runs: Run[] }>(`/api/v1/projects/${currentProject.id}/runs`)
				.then((r) => {
					runs = r.runs;
				})
				.catch(() => {
					runs = [];
				});
		}
	});

	const items = $derived.by(() => {
		const list: CommandItem[] = [];
		if (currentProject) {
			const base = `/p/${currentProject.slug}`;
			const nav = [
				{ label: 'Overview', href: base, icon: LayoutDashboard },
				{ label: 'Runs', href: `${base}/runs`, icon: Activity },
				{ label: 'Compare runs', href: `${base}/compare`, icon: LineChart },
				{ label: 'Sweeps', href: `${base}/sweeps`, icon: SlidersHorizontal },
				{ label: 'Model Registry', href: `${base}/registry`, icon: Package },
				{ label: 'Datasets', href: `${base}/datasets`, icon: Database },
				{ label: 'Board', href: `${base}/board`, icon: Kanban },
				{ label: 'Flows', href: `${base}/flows`, icon: Workflow },
				{ label: 'Run DAGs', href: `${base}/graphs`, icon: GitBranch },
				{ label: 'LLM Traces', href: `${base}/llm`, icon: BrainCircuit },
				{ label: 'Files', href: `${base}/files`, icon: Folder },
				{ label: 'Reports', href: `${base}/reports`, icon: FileText },
				{ label: 'Wall mode', href: `/wall/${currentProject.slug}`, icon: Maximize2 },
				{ label: 'Project Settings', href: `${base}/settings`, icon: Settings2 }
			];
			for (const n of nav) {
				list.push({
					id: `nav:${n.href}`,
					group: currentProject.name,
					label: n.label,
					hint: n.href,
					href: n.href,
					icon: n.icon
				});
			}
			for (const r of runs.slice(0, 30)) {
				list.push({
					id: `run:${r.id}`,
					group: 'Runs',
					label: r.key,
					hint: `${r.state}${r.name ? ` · ${r.name}` : ''}`,
					href: `${base}/runs/${r.id}`,
					icon: Activity
				});
			}
		}

		for (const p of projects) {
			list.push({
				id: `proj:${p.id}`,
				group: 'Projects',
				label: p.name,
				hint: p.slug,
				href: `/p/${p.slug}`,
				icon: LayoutDashboard
			});
		}
		list.push({
			id: 'global:settings',
			group: 'Global',
			label: 'Account & Compute Settings',
			hint: '/settings',
			href: '/settings',
			icon: Settings2
		});

		const q = query.trim().toLowerCase();
		if (!q) return list.slice(0, 18);
		return list
			.filter((item) => `${item.group} ${item.label} ${item.hint ?? ''}`.toLowerCase().includes(q))
			.slice(0, 20);
	});

	$effect(() => {
		if (activeIndex >= items.length) activeIndex = Math.max(0, items.length - 1);
	});

	function select(item: CommandItem) {
		open = false;
		goto(item.href);
	}

	function onKeydown(e: KeyboardEvent) {
		if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'k') {
			e.preventDefault();
			open = !open;
			return;
		}
		if (!open) return;
		if (e.key === 'Escape') {
			e.preventDefault();
			open = false;
		} else if (e.key === 'ArrowDown') {
			e.preventDefault();
			if (items.length) activeIndex = (activeIndex + 1) % items.length;
		} else if (e.key === 'ArrowUp') {
			e.preventDefault();
			if (items.length) activeIndex = (activeIndex - 1 + items.length) % items.length;
		} else if (e.key === 'Enter' && items[activeIndex]) {
			e.preventDefault();
			select(items[activeIndex]);
		}
	}
</script>

<svelte:window onkeydown={onKeydown} />

{#if open}
	<div
		class="fixed inset-0 z-50 flex items-start justify-center bg-black/55 px-3 pt-20 backdrop-blur-xs"
		role="dialog"
		aria-modal="true"
		aria-label="Command palette"
		onclick={(e) => {
			if (e.target === e.currentTarget) open = false;
		}}
	>
		<div class="w-full max-w-lg overflow-hidden rounded-xl border border-border bg-card shadow-2xl">
			<div class="flex items-center gap-2 border-b border-border px-3 py-2.5">
				<Search size={14} class="shrink-0 text-muted-foreground" />
				<input
					bind:this={inputEl}
					bind:value={query}
					placeholder="Jump to page, run, or project…"
					class="w-full bg-transparent text-xs outline-none placeholder:text-muted-foreground"
				/>
				<kbd class="rounded border border-border bg-muted px-1.5 py-0.5 font-mono text-[10px] text-muted-foreground">
					ESC
				</kbd>
			</div>
			<div class="max-h-80 overflow-y-auto p-1.5">
				{#each items as item, idx (item.id)}
					{@const Icon = item.icon}
					<button
						type="button"
						class="flex w-full items-center gap-2.5 rounded-md px-2.5 py-2 text-left text-xs transition {idx === activeIndex
							? 'bg-brand/15 text-foreground'
							: 'text-muted-foreground hover:bg-muted/60 hover:text-foreground'}"
						onclick={() => select(item)}
						onmouseenter={() => (activeIndex = idx)}
					>
						<Icon size={13} class="shrink-0" />
						<span class="min-w-0 flex-1 truncate font-medium text-foreground">{item.label}</span>
						{#if item.hint}
							<span class="max-w-44 truncate font-mono text-[10px] text-muted-foreground">{item.hint}</span>
						{/if}
						<span class="rounded bg-muted px-1.5 py-0.5 text-[9.5px] text-muted-foreground">
							{item.group}
						</span>
					</button>
				{:else}
					<p class="px-3 py-6 text-center text-xs text-muted-foreground">No matching destinations.</p>
				{/each}
			</div>
		</div>
	</div>
{/if}
