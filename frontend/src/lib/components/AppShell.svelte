<script lang="ts">
	import { goto } from '$app/navigation';
	import { page } from '$app/state';
	import { api } from '#lib/api';
	import CommandPalette from '#lib/components/CommandPalette.svelte';
	import Toaster from '#lib/components/Toaster.svelte';
	import { labs } from '#lib/labs.svelte';
	import { session } from '#lib/session.svelte';
	import type { Project } from '#lib/types';
	import * as Sidebar from '#lib/components/ui/sidebar/index.js';
	import { Separator } from '#lib/components/ui/separator/index.js';
	import {
		Activity, BrainCircuit, FlaskConical, GitBranch, Kanban, LayoutDashboard, LineChart, LogOut,
		Database, FileText, Folder, Maximize2, Package, Search, Settings2, SlidersHorizontal, Workflow
	} from 'lucide-svelte';
	import type { Snippet } from 'svelte';

	let { children }: { children?: Snippet } = $props();

	let projects = $state<Project[]>([]);
	let loaded = $state(false);
	let paletteOpen = $state(false);

	$effect(() => {
		if (!session.user || loaded) return;
		api.get<{ projects: Project[] }>('/api/v1/projects')
			.then((r) => { projects = r.projects; })
			.catch(() => { projects = []; })
			.finally(() => { loaded = true; });
	});

	$effect(() => {
		if (session.user) labs.load();
	});

	const labName = $derived(labs.orgs[0]?.name || 'SPICE Monitor');

	const param = $derived(page.params.project ?? '');
	const current = $derived(projects.find((p) => p.id === param || p.slug === param));
	const base = $derived(current ? `/p/${current.slug}` : '');
	const here = $derived(page.url.pathname);
	const links = $derived(
		current
			? [
					{ href: base, label: 'Overview', icon: LayoutDashboard },
					{ href: `${base}/runs`, label: 'Runs', icon: Activity },
					{ href: `${base}/compare`, label: 'Compare', icon: LineChart },
					{ href: `${base}/board`, label: 'Board', icon: Kanban },
					{ href: `${base}/flows`, label: 'Flows', icon: Workflow },
					{ href: `${base}/graphs`, label: 'Run DAGs', icon: GitBranch },
					{ href: `${base}/registry`, label: 'Registry', icon: Package },
					{ href: `${base}/datasets`, label: 'Datasets', icon: Database },
					{ href: `${base}/files`, label: 'Files', icon: Folder },
					{ href: `${base}/sweeps`, label: 'Sweeps', icon: SlidersHorizontal },
					{ href: `${base}/llm`, label: 'LLM traces', icon: BrainCircuit },
					{ href: `${base}/reports`, label: 'Reports', icon: FileText },
					{ href: `${base}/settings`, label: 'Settings', icon: Settings2 },
					{ href: `/wall/${current.slug}`, label: 'Wall', icon: Maximize2 }
				]
			: []
	);

	const sections: Record<string, string> = {
		runs: 'Runs',
		compare: 'Compare',
		board: 'Board',
		flows: 'Flows',
		graphs: 'Run DAGs',
		registry: 'Registry',
		datasets: 'Datasets',
		files: 'Files',
		sweeps: 'Sweeps',
		llm: 'LLM traces',
		reports: 'Reports',
		settings: 'Settings'
	};
	const pageTitles: Record<string, string> = {
		'/settings': 'Settings',
		'/settings/tokens': 'API tokens',
		'/settings/admin': 'Admin'
	};
	const title = $derived(
		pageTitles[here.replace(/\/$/, '')] ??
			(!current
				? 'Projects'
				: here === base || here === base + '/'
					? 'Overview'
					: (sections[here.slice(base.length + 1).split('/')[0]] ?? 'Overview'))
	);

	const isActive = (href: string) =>
		href === base ? here === base || here === base + '/' : here.startsWith(href);

	// On a phone the sidebar collapses into a sheet, so the four destinations
	// an operator checks most stay one tap away along the bottom edge.
	const bottom = $derived(
		current
			? [
					{ href: base, label: 'Home', icon: LayoutDashboard },
					{ href: `${base}/runs`, label: 'Runs', icon: Activity },
					{ href: `${base}/sweeps`, label: 'Sweeps', icon: SlidersHorizontal },
					{ href: `${base}/settings`, label: 'Settings', icon: Settings2 }
				]
			: []
	);

	async function logout() {
		await api.post('/api/v1/auth/logout').catch(() => {});
		session.clear();
		projects = [];
		loaded = false;
		goto('/login');
	}
</script>

<Sidebar.Provider
	style="--sidebar-width: calc(var(--spacing) * 60); --header-height: calc(var(--spacing) * 12);"
>
	<Sidebar.Root collapsible="icon" variant="inset">
		<Sidebar.Header>
			<Sidebar.Menu>
				<Sidebar.MenuItem>
					<Sidebar.MenuButton size="lg" class="data-[slot=sidebar-menu-button]:!p-1.5">
						{#snippet child({ props })}
							<a href="/" {...props}>
								<span class="grid size-8 shrink-0 place-items-center rounded-md bg-brand/15 text-brand">
									<FlaskConical size={17} />
								</span>
								<span class="grid flex-1 text-start text-sm leading-tight">
									<span class="truncate font-semibold">{labName}</span>
									<span class="truncate text-xs text-muted-foreground">
										{projects.length} project{projects.length === 1 ? '' : 's'}
									</span>
								</span>
							</a>
						{/snippet}
					</Sidebar.MenuButton>
				</Sidebar.MenuItem>
			</Sidebar.Menu>
		</Sidebar.Header>

		<Sidebar.Content>
			<Sidebar.Group>
				<Sidebar.GroupLabel>Projects</Sidebar.GroupLabel>
				<Sidebar.Menu>
					{#each projects as project (project.id)}
						<Sidebar.MenuItem>
							<Sidebar.MenuButton isActive={current?.id === project.id} tooltipContent={project.name}>
								{#snippet child({ props })}
									<a href="/p/{project.slug}" {...props}>
										<span class="size-1.5 shrink-0 rounded-full bg-brand/70"></span>
										<span class="truncate">{project.name}</span>
									</a>
								{/snippet}
							</Sidebar.MenuButton>
						</Sidebar.MenuItem>
					{:else}
						<Sidebar.MenuItem>
							<p class="px-2 py-1 text-xs text-muted-foreground group-data-[collapsible=icon]:hidden">
								No projects yet.
							</p>
						</Sidebar.MenuItem>
					{/each}
				</Sidebar.Menu>
			</Sidebar.Group>

			{#if current}
				<Sidebar.Group>
					<Sidebar.GroupLabel>{current.name}</Sidebar.GroupLabel>
					<Sidebar.Menu>
						{#each links as link (link.href)}
							{@const Icon = link.icon}
							<Sidebar.MenuItem>
								<Sidebar.MenuButton isActive={isActive(link.href)} tooltipContent={link.label}>
									{#snippet child({ props })}
										<a href={link.href} {...props}>
											<Icon />
											<span>{link.label}</span>
										</a>
									{/snippet}
								</Sidebar.MenuButton>
							</Sidebar.MenuItem>
						{/each}
					</Sidebar.Menu>
				</Sidebar.Group>
			{/if}
		</Sidebar.Content>

		<Sidebar.Footer>
			<Sidebar.Menu>
				<Sidebar.MenuItem>
					<Sidebar.MenuButton isActive={here.startsWith('/settings')} tooltipContent="Settings">
						{#snippet child({ props })}
							<a href="/settings" {...props}>
								<Settings2 />
								<span>Settings</span>
							</a>
						{/snippet}
					</Sidebar.MenuButton>
				</Sidebar.MenuItem>
				<Sidebar.MenuItem>
					<Sidebar.MenuButton size="lg" onclick={logout} tooltipContent="Sign out">
						<span class="grid size-8 shrink-0 place-items-center rounded-md bg-muted text-xs font-semibold uppercase">
							{(session.user?.name || session.user?.email || '?').slice(0, 2)}
						</span>
						<span class="grid flex-1 text-start text-sm leading-tight">
							<span class="truncate font-medium">{session.user?.name || session.user?.email}</span>
							<span class="truncate text-xs text-muted-foreground">{session.user?.email}</span>
						</span>
						<LogOut class="ms-auto" />
					</Sidebar.MenuButton>
				</Sidebar.MenuItem>
			</Sidebar.Menu>
		</Sidebar.Footer>
	</Sidebar.Root>

	<Sidebar.Inset class="min-w-0 overflow-x-hidden">
		<header class="flex h-(--header-height) w-full min-w-0 shrink-0 items-center gap-2 border-b px-4">
			<Sidebar.Trigger class="-ms-1" />
			<Separator orientation="vertical" class="mx-1 data-[orientation=vertical]:h-4" />
			<h1 class="truncate text-sm font-medium">{title}</h1>
			{#if current}
				<span class="truncate text-xs text-muted-foreground">{current.name}</span>
			{/if}
			<button
				type="button"
				class="ms-auto inline-flex items-center gap-2 rounded-md border border-border bg-muted/40 px-2.5 py-1 text-[11px] text-muted-foreground transition hover:bg-muted hover:text-foreground"
				onclick={() => (paletteOpen = true)}
				title="Quick jump (Cmd/Ctrl + K)"
			>
				<Search size={12} />
				<span class="hidden sm:inline">Search…</span>
				<kbd class="rounded border border-border bg-background px-1 font-mono text-[9.5px]">⌘K</kbd>
			</button>
		</header>
		<div class="min-w-0 flex-1 pb-16 md:pb-0">
			{@render children?.()}
		</div>
		{#if current}
			<nav class="fixed inset-x-0 bottom-0 z-30 grid grid-cols-4 border-t border-border bg-background/95 pb-[env(safe-area-inset-bottom)] backdrop-blur md:hidden">
				{#each bottom as link (link.href)}
					{@const Icon = link.icon}
					<a
						href={link.href}
						class="flex flex-col items-center gap-0.5 py-2 text-[10px]"
						class:text-brand={isActive(link.href)}
						class:text-muted-foreground={!isActive(link.href)}
					>
						<Icon size={17} />
						<span>{link.label}</span>
					</a>
				{/each}
			</nav>
		{/if}
	</Sidebar.Inset>
</Sidebar.Provider>

<CommandPalette bind:open={paletteOpen} {projects} currentProject={current ?? null} />
<Toaster />