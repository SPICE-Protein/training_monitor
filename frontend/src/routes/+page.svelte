<script lang="ts">
	import { api, apiErrorMessage } from '#lib/api';
	import Badge from '#lib/components/ui/badge.svelte';
	import Button from '#lib/components/ui/button.svelte';
	import Card from '#lib/components/ui/card.svelte';
	import Dialog from '#lib/components/ui/dialog.svelte';
	import Input from '#lib/components/ui/input.svelte';
	import Label from '#lib/components/ui/label.svelte';
	import Select from '#lib/components/ui/select.svelte';
	import Textarea from '#lib/components/ui/textarea.svelte';
	import { session } from '#lib/session.svelte';
	import type { AdapterSchema, DashboardPreset, Org, Project } from '#lib/types';
	import { ago } from '#lib/format';
	import { ArrowRight, FolderPlus, KeyRound, Plus } from 'lucide-svelte';

	let projects = $state<Project[]>([]);
	let sharedRuns = $state<
		{ id: string; key: string; state: string; updated_at: number; project_name: string; project_slug: string }[]
	>([]);
	let orgs = $state<Org[]>([]);
	let loading = $state(true);
	let error = $state('');

	let wizard = $state(false);
	let step = $state(1);
	let busy = $state(false);
	let formError = $state('');

	let orgId = $state('');
	let name = $state('');
	let slug = $state('');
	let description = $state('');
	let kind = $state('generic');
	let sourceType = $state('csv-dir');
	let buildDir = $state('');
	let dataDir = $state('');
	let eventDir = $state('');
	let gitUrl = $state('');
	let gitBranch = $state('');
	let gitFolder = $state('');
	let adapter = $state('none');
	let execValues = $state<Record<string, string>>({});
	let adapters = $state<AdapterSchema[]>([]);
	let presets = $state<DashboardPreset[]>([]);
	let memberEmail = $state('');
	let memberRole = $state('member');
	let newOrg = $state('');
	let sshTest = $state('');
	let sshTesting = $state(false);

	const adapterFields = $derived(
		adapters.find((item) => item.name === adapter)?.fields ?? []
	);
	const adapterInfo = $derived(adapters.find((item) => item.name === adapter));
	const preset = $derived(presets.find((item) => item.kind === kind));

	const canNext = $derived(
		step === 1
			? !!orgId && !!name && !!slug
			: step === 2
				? !!gitUrl.trim() || (sourceType === 'spice-state' && !!buildDir) || (sourceType === 'csv-dir' && !!dataDir) ||
					(sourceType === 'event-dir' && !!eventDir) || sourceType === 'ingest'
				: step === 3
					? adapterFields
							.filter((field) => field.required)
							.every((field) => (execValues[field.name] ?? '').trim())
					: true
	);

	async function loadCatalog() {
		try {
			const [a, p] = await Promise.all([
				api.get<{ adapters: AdapterSchema[] }>('/api/v1/exec/adapters'),
				api.get<{ presets: DashboardPreset[] }>('/api/v1/panels/presets')
			]);
			adapters = a.adapters;
			presets = p.presets;
		} catch (err) {
			error = apiErrorMessage(err);
		}
	}

	function chooseAdapter(name: string) {
		adapter = name;
		sshTest = '';
		const fields = adapters.find((item) => item.name === name)?.fields ?? [];
		execValues = Object.fromEntries(
			fields
				.filter((field) => field.default !== undefined)
				.map((field) => [field.name, String(field.default)])
		);
	}

	async function testSsh(): Promise<boolean> {
		const host = (execValues.ssh_host ?? '').trim();
		if (!host) {
			sshTest = 'Fill in the SSH host first.';
			return false;
		}
		sshTesting = true;
		sshTest = '';
		try {
			const out = await api.post<{ ok: boolean; detail: string }>('/api/v1/admin/ssh/test', {
				host
			});
			sshTest = `${out.ok ? 'OK' : 'Failed'}: ${out.detail}`;
			return out.ok;
		} catch (err) {
			sshTest = apiErrorMessage(err);
			return false;
		} finally {
			sshTesting = false;
		}
	}

	async function next() {
		formError = '';
		// A new Slurm project is the moment to prove the monitor key works,
		// not the first session. Only an administrator can run the check.
		if (step === 3 && adapter === 'slurm' && session.user?.is_admin) {
			const host = (execValues.ssh_host ?? '').trim();
			if (host && !sshTest.startsWith('OK')) {
				const ok = await testSsh();
				if (!ok) {
					formError =
						'The monitor could not log in to that host. Install the public key from Admin → Cluster SSH key, or clear the SSH host to run on the login node.';
					return;
				}
			}
		}
		step += 1;
	}

	async function refresh() {
		loading = true;
		try {
			const [p, o, s] = await Promise.all([
				api.get<{ projects: Project[] }>('/api/v1/projects'),
				api.get<{ orgs: Org[] }>('/api/v1/orgs'),
				api.get<{ runs: typeof sharedRuns }>('/api/v1/shared/runs')
			]);
			projects = p.projects;
			orgs = o.orgs;
			sharedRuns = s.runs;
			if (!orgId && orgs.length) orgId = orgs[0].id;
		} catch (err) {
			error = apiErrorMessage(err);
		} finally {
			loading = false;
		}
	}

	$effect(() => { refresh(); });
	$effect(() => { loadCatalog(); });

	function slugify(value: string) {
		return value.toLowerCase().replace(/[^a-z0-9-]+/g, '-').replace(/^-+|-+$/g, '').slice(0, 40);
	}

	function openWizard() {
		step = 1;
		formError = '';
		name = '';
		slug = '';
		description = '';
		kind = 'generic';
		sourceType = 'csv-dir';
		buildDir = '';
		dataDir = '';
		eventDir = '';
		gitUrl = '';
		gitBranch = '';
		gitFolder = '';
		adapter = 'none';
		execValues = {};
		sshTest = '';
		wizard = true;
	}

	async function createOrg() {
		if (!newOrg.trim()) return;
		try {
			const slugBase = slugify(newOrg) || 'org';
			const created = await api.post<Org>('/api/v1/orgs', { slug: slugBase, name: newOrg.trim() });
			orgs = [...orgs, created];
			orgId = created.id;
			newOrg = '';
		} catch (err) {
			formError = apiErrorMessage(err);
		}
	}

	function buildConfig() {
		const config: Record<string, any> = {
			source: { type: sourceType },
			adapter
		};
		if (sourceType === 'spice-state' && buildDir) config.source.build_dir = buildDir;
		if (sourceType === 'csv-dir' && dataDir) config.source.dir = dataDir;
		if (sourceType === 'event-dir' && eventDir) config.source.dir = eventDir;
		if (adapter !== 'none') {
			const exec: Record<string, string | number> = {};
			for (const field of adapterFields) {
				const raw = (execValues[field.name] ?? '').trim();
				if (!raw) continue;
				exec[field.name] = field.type === 'number' ? Number(raw) : raw;
			}
			config.exec = exec;
		}
		return config;
	}

	async function create() {
		busy = true;
		formError = '';
		try {
			const made = await api.post<{ id: string; slug: string }>('/api/v1/projects', {
				org_id: orgId, slug, name, description, kind, config: buildConfig()
			});
			if (memberEmail.trim()) {
				await api.post(`/api/v1/projects/${made.id}/members`, { email: memberEmail.trim(), role: memberRole });
			}
			let gitError = '';
			if (gitUrl.trim()) {
				try {
					await api.post(`/api/v1/projects/${made.id}/git/sync`, {
						url: gitUrl.trim(),
						branch: gitBranch.trim(),
						directory: gitFolder.trim()
					});
				} catch (err) {
					gitError = apiErrorMessage(err);
				}
			}
			wizard = false;
			if (gitUrl.trim()) {
				const query = gitError ? `?git_error=${encodeURIComponent(gitError)}` : '';
				window.location.href = `/p/${made.slug}/files${query}`;
				return;
			}
			await refresh();
		} catch (err) {
			formError = apiErrorMessage(err);
		} finally {
			busy = false;
		}
	}

	const steps = ['Basics', 'Data source', 'Execution', 'Access'];
</script>

<svelte:head><title>Projects · SPICE Monitor</title></svelte:head>

<div class="mx-auto max-w-6xl px-6 py-8">
	<header class="flex flex-wrap items-end justify-between gap-3">
		<div>
			<h1 class="text-2xl font-semibold tracking-tight">Projects</h1>
			<p class="mt-1 text-sm text-muted-foreground">
				One project per training lineage. Metrics, flows and members are scoped to it.
			</p>
		</div>
		<Button onclick={openWizard}><Plus size={15} /> New project</Button>
	</header>

	{#if error}
		<p class="mt-6 rounded-md border border-destructive/30 bg-destructive/10 px-3 py-2 text-xs text-destructive">{error}</p>
	{/if}

	{#if sharedRuns.length}
		<div class="mt-6">
			<h2 class="text-xs font-semibold uppercase tracking-wide text-muted-foreground">Shared with me</h2>
			<div class="mt-2 grid gap-3 md:grid-cols-2 xl:grid-cols-3">
				{#each sharedRuns as item (item.id)}
					<a href={`/p/${item.project_slug}/runs/${item.id}`} class="group">
						<Card class="h-full transition-colors group-hover:border-brand/40">
							<div class="flex items-start justify-between gap-3">
								<div class="min-w-0">
									<h3 class="truncate font-mono text-sm font-semibold">{item.key}</h3>
									<p class="mt-0.5 truncate text-[11px] text-muted-foreground">{item.project_name}</p>
								</div>
								<Badge tone={item.state === 'done' ? 'success' : item.state === 'failed' ? 'danger' : 'warning'}>{item.state}</Badge>
							</div>
							<p class="mt-3 text-[10px] text-muted-foreground/70">updated {ago(item.updated_at)}</p>
						</Card>
					</a>
				{/each}
			</div>
		</div>
	{/if}

	{#if loading}
		<p class="mt-10 text-sm text-muted-foreground">Loading…</p>
	{:else if !projects.length}
		<div class="mt-10 rounded-lg border border-dashed border-border bg-card/40 p-10 text-center">
			<FolderPlus class="mx-auto text-muted-foreground" size={28} />
			<h2 class="mt-3 text-sm font-semibold">No projects yet</h2>
			<p class="mx-auto mt-1 max-w-md text-xs text-muted-foreground">
				Point a project at a build directory and it starts ingesting metrics on its own, or create one for a kernel that pushes with a token.
			</p>
			<Button class="mt-4" variant="outline" onclick={openWizard}>Create the first project</Button>
		</div>
	{:else}
		<div class="mt-6 grid gap-3 md:grid-cols-2 xl:grid-cols-3">
			{#each projects as project (project.id)}
				<a href="/p/{project.slug}" class="group">
					<Card class="h-full transition-colors group-hover:border-brand/40">
						<div class="flex items-start justify-between gap-3">
							<div class="min-w-0">
								<h2 class="truncate text-sm font-semibold">{project.name}</h2>
								<p class="mt-0.5 font-mono text-[11px] text-muted-foreground">{project.slug}</p>
							</div>
							<ArrowRight size={15} class="shrink-0 text-muted-foreground transition-transform group-hover:translate-x-0.5 group-hover:text-brand" />
						</div>
						<p class="mt-3 line-clamp-2 min-h-8 text-xs leading-relaxed text-muted-foreground">
							{project.description || 'No description.'}
						</p>
						<div class="mt-3 flex flex-wrap items-center gap-1.5">
							{#if project.kind !== 'generic'}
								<Badge tone="info">{project.kind}</Badge>
							{/if}
							{#if project.config?.adapter && project.config.adapter !== 'none'}
								<Badge>{project.config.adapter}</Badge>
							{/if}
							{#if project.config?.source?.type === 'event-dir'}
								<Badge tone="muted">TensorBoard logdir</Badge>
							{:else if project.config?.source?.type === 'csv-dir'}
								<Badge tone="muted">CSV directory</Badge>
							{/if}
							{#if project.config?.source?.build_dir}
								<Badge tone="muted">watched dir</Badge>
							{/if}
							<span class="ml-auto text-[10px] text-muted-foreground/70">created {ago(project.created_at)}</span>
						</div>
					</Card>
				</a>
			{/each}
		</div>
	{/if}
</div>

<Dialog bind:open={wizard} title="New project" description="Four short steps. You can change everything later in Settings." wide>
	<div class="flex items-center gap-1 pb-4">
		{#each steps as label, i (label)}
			<div class="flex items-center gap-1">
				<span
					class="grid h-6 w-6 place-items-center rounded-full text-[11px] font-semibold {step === i + 1
						? 'bg-primary text-primary-foreground'
						: step > i + 1
							? 'bg-brand/15 text-brand'
							: 'bg-muted text-muted-foreground'}"
				>{i + 1}</span>
				<span class="text-[11px] {step === i + 1 ? 'text-foreground' : 'text-muted-foreground'}">{label}</span>
				{#if i < steps.length - 1}<span class="mx-1 h-px w-6 bg-border"></span>{/if}
			</div>
		{/each}
	</div>

	{#if step === 1}
		<div class="space-y-4">
			<div>
				<Label for="org">Organisation</Label>
				<div class="flex gap-2">
					<Select id="org" bind:value={orgId} class="flex-1">
						{#each orgs as org (org.id)}<option value={org.id}>{org.name}</option>{/each}
					</Select>
				</div>
				{#if !orgs.length}
					<div class="mt-2 flex gap-2">
						<Input bind:value={newOrg} placeholder="New organisation name" class="h-8" />
						<Button size="sm" variant="outline" onclick={createOrg}>Create</Button>
					</div>
				{/if}
			</div>
			<div class="grid gap-3 sm:grid-cols-2">
				<div>
					<Label for="pname">Name</Label>
					<Input id="pname" bind:value={name} placeholder="Posttrain lineage v3"
						onkeydown={() => { if (!slug) slug = slugify(name); }} />
				</div>
				<div>
					<Label for="pslug">Slug</Label>
					<Input id="pslug" bind:value={slug} placeholder="posttrain-v3" />
				</div>
			</div>
			<div>
				<Label for="pdesc">Description</Label>
				<Textarea id="pdesc" bind:value={description} rows={3} placeholder="What this lineage trains, and why." />
			</div>
			<div>
				<Label for="pkind">Dashboard preset</Label>
				<Select
					id="pkind"
					value={kind}
					onchange={(e) => (kind = (e.currentTarget as HTMLSelectElement).value)}
				>
					{#each presets as item (item.kind)}
						<option value={item.kind}>{item.label}</option>
					{/each}
					{#if !presets.length}<option value="generic">Generic metrics</option>{/if}
				</Select>
				<p class="mt-1.5 text-[11px] text-muted-foreground">
					{preset?.description ?? 'Only picks the starting dashboard; every panel still reads whatever the run publishes.'}
				</p>
			</div>
		</div>
	{:else if step === 2}
		<div class="space-y-4">
			<div>
				<Label for="src">Where do metrics come from?</Label>
				<Select id="src" bind:value={sourceType}>
					<option value="csv-dir">Local directory of runs (recommended)</option>
					<option value="event-dir">TensorBoard event logdir</option>
					<option value="spice-state">SPICE post-train state directory</option>
					<option value="ingest">Push only (API token + URL)</option>
				</Select>
				<p class="mt-1.5 text-[11px] leading-relaxed text-muted-foreground">
					{sourceType === 'csv-dir'
						? 'Each subfolder is a run with a metrics.csv: a step column, one column per metric. Other CSVs become tables. Any trainer can write this.'
						: sourceType === 'event-dir'
							? 'Point at the logdir your trainer already writes. Each folder holding events.out.tfevents.* is one run, read incrementally with no SDK and no TensorFlow install.'
							: sourceType === 'spice-state'
								? 'The server watches build_dir/state/runs/posttrain/* for metrics, coverage and candidate CSVs. Training code does not change.'
								: 'A kernel posts metrics with a project token. Use the spice_track.py client or plain HTTP.'}
				</p>
			</div>
			{#if sourceType === 'csv-dir'}
				<div>
					<Label for="datadir">Runs directory</Label>
					<Input id="datadir" bind:value={dataDir} placeholder="/data/experiments" />
					<p class="mt-1.5 text-[11px] text-muted-foreground">One subfolder per run, each with <code>metrics.csv</code>. The file may be written while the server runs; only new lines are read.</p>
				</div>
			{:else if sourceType === 'event-dir'}
				<div>
					<Label for="eventdir">TensorBoard logdir</Label>
					<Input id="eventdir" bind:value={eventDir} placeholder="/data/tensorboard" />
					<p class="mt-1.5 text-[11px] text-muted-foreground">A run is the nearest folder containing <code>events.out.tfevents.*</code>. <code>rank0</code>/<code>rank1</code> subfolders fold into their parent. Scalars and hparams are read; a half-written record waits for the next scan.</p>
				</div>
			{:else if sourceType === 'spice-state'}
				<div>
					<Label for="build">Build directory</Label>
					<Input id="build" bind:value={buildDir} placeholder="/root/spice_posttrain/build/kaggle_posttrain" />
					<p class="mt-1.5 text-[11px] text-muted-foreground">The folder that contains <code>state/</code> and <code>supervisor.log</code>.</p>
				</div>
			{/if}
			<div class="border-t border-border pt-4">
				<Label for="giturl">Seed the workspace from Git (optional)</Label>
				<Input id="giturl" bind:value={gitUrl} placeholder="git@github.com:lab/trainer.git" />
				<div class="mt-2 grid gap-2 sm:grid-cols-2">
					<Input bind:value={gitBranch} placeholder="Branch (default branch if empty)" />
					<Input bind:value={gitFolder} placeholder="Folder (repository name if empty)" />
				</div>
				<p class="mt-1.5 text-[11px] leading-relaxed text-muted-foreground">
					Cloned into the project workspace with the monitor's SSH key. For a private repository, add the public key shown on the Files page as a read-only deploy key, then retry the sync. Large checkpoints and datasets do not belong in Git.
				</p>
			</div>
		</div>
	{:else if step === 3}
		<div class="space-y-4">
			<div>
				<Label for="adapter">Execution adapter</Label>
				<Select
					id="adapter"
					value={adapter}
					onchange={(e) => chooseAdapter((e.currentTarget as HTMLSelectElement).value)}
				>
					{#each adapters as item (item.name)}
						<option value={item.name}>{item.label}</option>
					{/each}
					{#if !adapters.length}<option value="none">None (watch only)</option>{/if}
				</Select>
				{#if adapterInfo?.description}
					<p class="mt-1.5 text-[11px] leading-relaxed text-muted-foreground">{adapterInfo.description}</p>
				{/if}
			</div>
			{#if adapterFields.length}
				<div class="grid gap-3 sm:grid-cols-2">
					{#each adapterFields as field (field.name)}
						<div class={field.name === 'command' ? 'sm:col-span-2' : ''}>
							<Label for={`exec-${field.name}`}>
								{field.label}{field.required ? '' : ' (optional)'}
							</Label>
							<Input
								id={`exec-${field.name}`}
								type={field.type === 'number' ? 'number' : 'text'}
								placeholder={field.placeholder ?? ''}
								value={execValues[field.name] ?? ''}
								oninput={(e) =>
									(execValues[field.name] = (e.currentTarget as HTMLInputElement).value)}
							/>
							{#if field.help}
								<p class="mt-1.5 text-[11px] text-muted-foreground">{field.help}</p>
							{/if}
						</div>
					{/each}
				</div>
			{/if}
			{#if adapter === 'slurm' && session.user?.is_admin}
				<div class="flex flex-wrap items-center gap-2">
					<Button variant="outline" size="sm" onclick={testSsh} disabled={sshTesting}>
						<KeyRound size={12} /> {sshTesting ? 'Trying…' : 'Test login'}
					</Button>
					<span class="text-[11px] {sshTest.startsWith('OK') ? 'text-success' : 'text-destructive'}">{sshTest}</span>
				</div>
				<p class="text-[11px] text-muted-foreground">
					Continue checks the login node first. The monitor's public key is under Admin → Cluster SSH key.
				</p>
			{/if}
		</div>
	{:else}
		<div class="space-y-4">
			<div class="rounded-md border border-border bg-muted/40 p-3 text-[11px] leading-relaxed text-muted-foreground">
				Two flows are created with the project: <span class="text-foreground">harvest.done</span> (continue until max episodes, then next protein) and
				<span class="text-foreground">session.failed</span> (retry up to three times, then stop). Both open in the visual editor.
			</div>
			<div class="grid gap-3 sm:grid-cols-[1fr_auto]">
				<div>
					<Label for="member">Invite a project member (optional)</Label>
					<Input id="member" bind:value={memberEmail} placeholder="teammate@lab.org" />
				</div>
				<div>
					<Label for="role">Role</Label>
					<Select id="role" bind:value={memberRole}>
						<option value="viewer">viewer</option>
						<option value="editor">editor</option>
					</Select>
				</div>
			</div>
		</div>
	{/if}

	{#if formError}
		<p class="mt-4 rounded-md border border-destructive/30 bg-destructive/10 px-3 py-2 text-xs text-destructive">{formError}</p>
	{/if}

	<footer class="mt-6 flex items-center justify-between">
		<Button variant="ghost" onclick={() => (step = Math.max(1, step - 1))} disabled={step === 1}>Back</Button>
		{#if step < 4}
			<Button onclick={next} disabled={!canNext}>Continue</Button>
		{:else}
			<Button onclick={create} disabled={busy || !canNext}>{busy ? 'Creating…' : 'Create project'}</Button>
		{/if}
	</footer>
</Dialog>