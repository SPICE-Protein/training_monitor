<script lang="ts">
	import { goto } from '$app/navigation';
	import { page } from '$app/state';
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
	import { toast } from '#lib/toast.svelte';
	import type { AdapterSchema, Project, Profile, SourceSchema } from '#lib/types';
	import { copyText } from '#lib/clipboard';
	import { BellRing, Check, Copy, KeyRound, Trash2 } from 'lucide-svelte';

	let project = $state<Project | null>(null);
	let name = $state('');
	let description = $state('');
	let sourceType = $state('csv-dir');
	let sourceValues = $state<Record<string, string>>({});
	let adapter = $state('none');
	let execValues = $state<Record<string, string>>({});
	let adapters = $state<AdapterSchema[]>([]);
	let profiles = $state<Profile[]>([]);
	let sourceSchemas = $state<SourceSchema[]>([]);
	let refillEnabled = $state(false);
	let refillQueue = $state('');
	let refillSteps = $state('');
	let stalledAlerts = $state(false);
	let snippetLang = $state<'python' | 'curl'>('python');
	let members = $state<any[]>([]);
	let tokens = $state<any[]>([]);
	let error = $state('');
	let notice = $state('');

	let importRun = $state('');
	let importPath = $state('');
	let importMsg = $state('');

	let configuredAlerts = $state<{ name: string; type: string }[]>([]);
	let alertMsg = $state('');
	let alertTesting = $state(false);
	let deliveries = $state<any[]>([]);

	let sshTest = $state('');
	let sshTesting = $state(false);

	let memberEmail = $state('');
	let memberRole = $state('viewer');
	let tokenName = $state('kernel');
	let tokenScopes = $state<string[]>(['ingest']);
	let tokenPlain = $state('');
	let tokenOpen = $state(false);
	let copied = $state(false);

	const ALL_SCOPES = ['read', 'write', 'ingest', 'exec'];

	const snippetCode = $derived.by(() => {
		const slugOrId = project?.slug ?? 'my-project';
		const origin = typeof window !== 'undefined' ? window.location.origin : 'http://localhost:8080';
		if (snippetLang === 'python') {
			return `import stm\n\nwith stm.init(\n    project="${slugOrId}",\n    run="run-01",\n    url="${origin}",\n) as run:\n    for step in range(100):\n        run.log({"loss": 1.0 / (step + 1)}, step=step)\n        run.progress("train", current=step + 1, total=100, unit="step")`;
		}
		return `curl -X POST "${origin}/api/v1/projects/${slugOrId}/ingest/metrics" \\\n  -H "Authorization: Bearer $STM_TOKEN" \\\n  -H "Content-Type: application/json" \\\n  -d '{"run":"run-01","points":[{"key":"loss","step":1,"value":0.42}]}'`;
	});

	async function load() {
		try {
			const slug = page.params.project;
			const { projects } = await api.get<{ projects: Project[] }>('/api/v1/projects');
			project = projects.find((p) => p.slug === slug || p.id === slug) ?? null;
			if (!project) return;
			name = project.name;
			description = project.description;
			sourceType = project.config?.source?.type ?? 'csv-dir';
			sourceValues = Object.fromEntries(
				Object.entries(project.config?.source ?? {})
					.filter(([key, value]) => key !== 'type' && value != null)
					.map(([key, value]) => [key, String(value)])
			);
			adapter = project.config?.adapter ?? 'none';
			execValues = Object.fromEntries(
				Object.entries((project.config?.exec ?? {}) as Record<string, unknown>).map(([key, value]) => [
					key,
					value == null ? '' : String(value)
				])
			);
			const refill = project.config?.refill ?? {};
			refillEnabled = Boolean(refill.enabled);
			refillQueue = (refill.targets ?? refill.queue ?? []).join(', ');
			refillSteps = refill.max_steps
				? String(refill.max_steps)
				: refill.max_episodes
					? String(refill.max_episodes)
					: '';
			stalledAlerts = Boolean(project.config?.stalled_progress_alerts);
			members = (await api.get<{ members: any[] }>(`/api/v1/projects/${project.id}/members`)).members;
			const all = await api.get<{ tokens: any[] }>('/api/v1/auth/tokens');
			tokens = all.tokens.filter((t) => t.project_id === project?.id);
			deliveries = (await api.get<{ notifications: any[] }>(
				`/api/v1/projects/${project.id}/notifications?limit=5`
			)).notifications;
			configuredAlerts = (await api.get<{ channels: { name: string; type: string }[] }>(
				'/api/v1/alerts/configured'
			)).channels;
		} catch (err) {
			error = apiErrorMessage(err);
		}
	}

	$effect(() => { load(); });

	const adapterFields = $derived(
		adapters.find((item) => item.name === adapter)?.fields ?? []
	);
	const profile = $derived(profiles.find((item) => item.key === project?.kind));
	const sourceInfo = $derived(sourceSchemas.find((item) => item.type === sourceType));
	const sourceFields = $derived(sourceInfo?.fields ?? []);

	function chooseSource(type: string) {
		sourceType = type;
		const schema = sourceSchemas.find((item) => item.type === type);
		sourceValues = Object.fromEntries(
			(schema?.fields ?? [])
				.filter((field) => field.default !== undefined)
				.map((field) => [field.name, String(field.default)])
		);
	}

	$effect(() => {
		Promise.all([
			api.get<{ adapters: AdapterSchema[] }>('/api/v1/exec/adapters'),
			api.get<{ profiles: Profile[] }>('/api/v1/profiles'),
			api.get<{ sources: SourceSchema[] }>('/api/v1/sources')
		])
			.then(([a, p, s]) => {
				adapters = a.adapters;
				profiles = p.profiles;
				sourceSchemas = s.sources;
			})
			.catch(() => { adapters = []; });
	});

	async function testSsh() {
		const host = (execValues.ssh_host ?? '').trim();
		if (!host) {
			sshTest = 'Enter the SSH host first.';
			return;
		}
		sshTesting = true;
		sshTest = '';
		try {
			const out = await api.post<{ ok: boolean; detail: string }>('/api/v1/admin/ssh/test', {
				host
			});
			sshTest = `${out.ok ? 'OK' : 'Failed'}: ${out.detail}`;
		} catch (err) {
			sshTest = apiErrorMessage(err);
		} finally {
			sshTesting = false;
		}
	}

	function chooseAdapter(name: string) {
		adapter = name;
		const fields = adapters.find((item) => item.name === name)?.fields ?? [];
		execValues = Object.fromEntries(
			fields
				.filter((field) => field.default !== undefined)
				.map((field) => [field.name, String(field.default)])
		);
	}

	async function saveBasics() {
		if (!project) return;
		error = '';
		try {
			const config = { ...(project.config ?? {}) };
			const source: Record<string, string | number | boolean> = { type: sourceType };
			for (const field of sourceFields) {
				const raw = (sourceValues[field.name] ?? '').trim();
				if (!raw) continue;
				source[field.name] =
					field.type === 'number' ? Number(raw) : field.type === 'bool' ? raw === 'true' : raw;
			}
			config.source = source;
			config.adapter = adapter;
			// Before the catalog arrives the form has no fields; saving then
			// must not erase an exec block it cannot render.
			if (adapters.length) {
				const exec: Record<string, string | number> = {};
				for (const field of adapterFields) {
					const raw = (execValues[field.name] ?? '').trim();
					if (!raw) continue;
					exec[field.name] = field.type === 'number' ? Number(raw) : raw;
				}
				config.exec = exec;
			}
			const refill: Record<string, unknown> = { ...(project.config?.refill ?? {}) };
			refill.enabled = refillEnabled;
			const queue = refillQueue
				.split(/[,\s]+/)
				.map((tag) => tag.trim().toLowerCase())
				.filter(Boolean);
			if (queue.length) refill.targets = queue;
			else delete refill.targets;
			delete refill.queue;
			const steps = Number(refillSteps);
			if (refillSteps.trim() && Number.isFinite(steps) && steps > 0) {
				refill.max_steps = steps;
			} else {
				delete refill.max_steps;
			}
			delete refill.max_episodes;
			config.refill = refill;
			config.stalled_progress_alerts = stalledAlerts;
			const out = await api.patch<{ project: Project }>(`/api/v1/projects/${project.id}`, {
				name, description, config
			});
			project = { ...out.project, config: out.project.config as any };
			notice = 'Saved.';
			setTimeout(() => (notice = ''), 1500);
		} catch (err) {
			error = apiErrorMessage(err);
		}
	}

	async function importTensorboard() {
		if (!project || !importRun.trim() || !importPath.trim()) return;
		importMsg = '';
		try {
			const out = await api.post<{ points: number; skipped: number; files: number }>(
				`/api/v1/projects/${project.id}/import/tensorboard`,
				{ run: importRun.trim(), path: importPath.trim() }
			);
			importMsg = `${out.files} event files, ${out.points} points stored, ${out.skipped} already present. Refreshing re-imports nothing.`;
		} catch (err) {
			importMsg = apiErrorMessage(err);
		}
	}

	async function testAlert() {
		if (!project) return;
		alertTesting = true;
		alertMsg = '';
		try {
			const out = await api.post<{ results: { target: string; status: string; error?: string }[] }>(
				`/api/v1/projects/${project.id}/notifications/test`,
				{}
			);
			alertMsg = out.results
				.map((row) => `${row.target}: ${row.status}${row.error ? ` (${row.error})` : ''}`)
				.join(' · ');
		} catch (err) {
			alertMsg = apiErrorMessage(err);
		} finally {
			alertTesting = false;
		}
		deliveries = (await api.get<{ notifications: any[] }>(
			`/api/v1/projects/${project.id}/notifications?limit=5`
		)).notifications;
	}

	async function addMember() {
		if (!project || !memberEmail.trim()) return;
		try {
			await api.post(`/api/v1/projects/${project.id}/members`, {
				email: memberEmail.trim(), role: memberRole
			});
			memberEmail = '';
			members = (await api.get<{ members: any[] }>(`/api/v1/projects/${project.id}/members`)).members;
		} catch (err) {
			error = apiErrorMessage(err);
		}
	}

	async function removeMember(id: string) {
		if (!project) return;
		await api.del(`/api/v1/projects/${project.id}/members/${id}`);
		members = members.filter((m) => m.id !== id);
	}

	async function createToken() {
		if (!project) return;
		try {
			const out = await api.post<{ id: string; token: string }>('/api/v1/auth/tokens', {
				name: tokenName, scopes: tokenScopes, project_id: project.id
			});
			tokenPlain = out.token;
			tokenOpen = true;
			tokens = (await api.get<{ tokens: any[] }>('/api/v1/auth/tokens')).tokens.filter(
				(t) => t.project_id === project?.id
			);
		} catch (err) {
			error = apiErrorMessage(err);
		}
	}

	async function deleteToken(id: string) {
		await api.del(`/api/v1/auth/tokens/${id}`);
		tokens = tokens.filter((t) => t.id !== id);
	}

	async function archive() {
		if (!project) return;
		if (!confirm(`Archive ${project.name}? Data stays for 30 days; you can ask an admin to restore it.`)) return;
		await api.del(`/api/v1/projects/${project.id}`);
		goto('/');
	}

	function toggleScope(scope: string) {
		tokenScopes = tokenScopes.includes(scope)
			? tokenScopes.filter((s) => s !== scope)
			: [...tokenScopes, scope];
	}

	async function copy(text: string) {
		copied = await copyText(text);
		setTimeout(() => (copied = false), 1200);
	}
</script>

<svelte:head><title>Settings · {project?.name ?? 'Project'}</title></svelte:head>

<div class="mx-auto max-w-4xl space-y-4 px-3 py-4 sm:px-6 sm:py-6">
	<header>
		<p class="text-xs text-muted-foreground">{project?.name}</p>
		<h1 class="text-xl font-semibold tracking-tight">Project settings</h1>
	</header>

	{#if error}
		<p class="rounded-md border border-destructive/30 bg-destructive/10 px-3 py-2 text-xs text-destructive">{error}</p>
	{/if}
	{#if notice}
		<p class="rounded-md border border-success/30 bg-success/10 px-3 py-2 text-xs text-success">{notice}</p>
	{/if}

	{#if project}
		<Card title="Basics" description="Name, description and where metrics come from.">
			<div class="grid gap-3 sm:grid-cols-2">
				<div>
					<Label for="sname">Name</Label>
					<Input id="sname" bind:value={name} />
				</div>
				<div>
					<Label for="ssource">Source</Label>
					<Select
						id="ssource"
						value={sourceType}
						onchange={(e) => chooseSource((e.currentTarget as HTMLSelectElement).value)}
					>
						{#each sourceSchemas.filter((item) => !profile || profile.source_types.includes(item.type)) as item (item.type)}
							<option value={item.type}>{item.label}</option>
						{/each}
						<option value="ingest">Push only</option>
					</Select>
				</div>
				{#each sourceFields as field (field.name)}
					<div class="sm:col-span-2">
						<div class="flex items-center justify-between gap-2">
							<Label for={`ssource-${field.name}`}>
								{field.label}{field.required ? '' : ' (optional)'}
							</Label>
							<Button variant="ghost" size="sm" href={`/p/${project.slug}/files`}>Browse files</Button>
						</div>
						{#if field.type === 'bool'}
							<Select
								id={`ssource-${field.name}`}
								value={sourceValues[field.name] ?? 'true'}
								onchange={(e) => (sourceValues[field.name] = (e.currentTarget as HTMLSelectElement).value)}
							>
								<option value="true">yes</option>
								<option value="false">no</option>
							</Select>
						{:else}
							<Input
								id={`ssource-${field.name}`}
								type={field.type === 'number' ? 'number' : 'text'}
								placeholder={field.placeholder ?? ''}
								value={sourceValues[field.name] ?? ''}
								oninput={(e) => (sourceValues[field.name] = (e.currentTarget as HTMLInputElement).value)}
							/>
						{/if}
						{#if field.help}
							<p class="mt-1.5 text-xs text-muted-foreground">{field.help}</p>
						{/if}
					</div>
				{/each}
				{#if sourceInfo}
					<p class="text-xs text-muted-foreground sm:col-span-2">{sourceInfo.description}</p>
				{/if}
				<div class="sm:col-span-2">
					<Label for="sdesc">Description</Label>
					<Textarea id="sdesc" bind:value={description} rows={2} />
				</div>
				<div>
					<Label for="sadapter">Execution adapter</Label>
					<Select
						id="sadapter"
						value={adapter}
						onchange={(e) => chooseAdapter((e.currentTarget as HTMLSelectElement).value)}
					>
						{#each adapters as item (item.name)}
							<option value={item.name}>{item.label}</option>
						{/each}
						{#if !adapters.length}<option value={adapter}>{adapter}</option>{/if}
					</Select>
				</div>
				{#each adapterFields as field (field.name)}
					<div class={field.name === 'command' ? 'sm:col-span-2' : ''}>
						<Label for={`sexec-${field.name}`}>
							{field.label}{field.required ? '' : ' (optional)'}
						</Label>
						<Input
							id={`sexec-${field.name}`}
							type={field.type === 'number' ? 'number' : 'text'}
							placeholder={field.placeholder ?? ''}
							value={execValues[field.name] ?? ''}
							oninput={(e) =>
								(execValues[field.name] = (e.currentTarget as HTMLInputElement).value)}
						/>
						{#if field.help}
							<p class="mt-1.5 text-[11px] text-muted-foreground">{field.help}</p>
						{/if}
						{#if field.name === 'ssh_host' && session.user?.is_admin}
							<div class="mt-1.5 flex flex-wrap items-center gap-2">
								<Button variant="outline" size="sm" onclick={testSsh} disabled={sshTesting}>
									<KeyRound size={12} /> {sshTesting ? 'Trying…' : 'Test login'}
								</Button>
								<span class="text-[11px] {sshTest.startsWith('OK') ? 'text-success' : 'text-destructive'}">{sshTest}</span>
							</div>
							<p class="mt-1 text-[10px] text-muted-foreground">
								Uses the monitor key from Admin → Cluster SSH key.
							</p>
						{/if}
					</div>
				{/each}
				<div class="rounded-md border border-border/60 p-3 sm:col-span-2">
					<label class="flex items-center gap-2 text-sm font-medium">
						<input type="checkbox" bind:checked={refillEnabled} />
						Auto refill
					</label>
					<p class="mt-1 text-xs text-muted-foreground">
						When no job is active and the previous one finished cleanly, the monitor starts a job for the unfinished
						part of this queue. A failed, stopped or canceled job waits for a person.
					</p>
					<div class="mt-3 grid gap-3 sm:grid-cols-2">
						<div>
							<Label for="srefillq">Targets (optional)</Label>
							<Input
								id="srefillq"
								bind:value={refillQueue}
								placeholder="leave empty to use unfinished runs"
							/>
						</div>
						<div>
							<Label for="srefillep">Max steps per run</Label>
							<Input
								id="srefillep"
								type="number"
								bind:value={refillSteps}
								placeholder="40"
							/>
						</div>
					</div>
				</div>
				<div class="rounded-md border border-border/60 p-3 sm:col-span-2">
					<label class="flex items-center gap-2 text-sm font-medium">
						<input type="checkbox" bind:checked={stalledAlerts} />
						Stalled progress detection
					</label>
					<p class="mt-1 text-xs text-muted-foreground">
						Show a warning badge and diagnostic notice on Overview when a running progress bar has not updated for more than 10 minutes. Leave off for long-interval workloads.
					</p>
				</div>
			</div>
			<div class="mt-3 flex items-center justify-between gap-3">
				<button
					type="button"
					class="flex min-w-0 items-center gap-1 font-mono text-[10px] text-muted-foreground hover:text-foreground"
					onclick={() => copy(project?.id ?? '')}
					title={project.id}
				>
					{#if copied}<Check size={11} class="shrink-0" />{:else}<Copy size={11} class="shrink-0" />{/if}
					<span class="truncate">{project.id}</span>
				</button>
				<Button class="shrink-0" onclick={saveBasics}>Save</Button>
			</div>
		</Card>

		<Card title="Members" description="Guests get access to this project only. Org admins already see it.">
			<div class="flex flex-wrap items-end gap-2">
				<div class="flex-1">
					<Label for="memail">Email</Label>
					<Input id="memail" bind:value={memberEmail} placeholder="teammate@lab.org" class="h-8" />
				</div>
				<div>
					<Label for="mrole">Role</Label>
					<Select id="mrole" bind:value={memberRole} class="h-8 w-28">
						<option value="viewer">viewer</option>
						<option value="editor">editor</option>
					</Select>
				</div>
				<Button size="sm" variant="outline" onclick={addMember}>Add</Button>
			</div>
			<div class="mt-3 divide-y divide-border/50">
				{#each members as member (member.id)}
					<div class="flex items-center justify-between py-2">
						<div>
							<p class="text-xs">{member.email}</p>
							<p class="text-[10px] text-muted-foreground">{member.name}</p>
						</div>
						<div class="flex items-center gap-2">
							<Badge>{member.role}</Badge>
							<Button variant="ghost" size="icon" onclick={() => removeMember(member.id)} title="Remove">
								<Trash2 size={13} />
							</Button>
						</div>
					</div>
				{:else}
					<p class="py-2 text-xs text-muted-foreground">No guests. Org members can already open this project.</p>
				{/each}
			</div>
		</Card>

		<Card title="Project tokens" description="A kernel gets an ingest token bound to this project: write-only, no reads.">
			<div class="flex flex-wrap items-end gap-2">
				<div class="flex-1">
					<Label for="tname">Name</Label>
					<Input id="tname" bind:value={tokenName} class="h-8" />
				</div>
				<div class="flex items-center gap-1 pb-1">
					{#each ALL_SCOPES as scope (scope)}
						<button
							type="button"
							onclick={() => toggleScope(scope)}
							class="rounded-md border px-2 py-0.5 text-[10px] {tokenScopes.includes(scope)
								? 'border-brand/40 bg-brand/10 text-brand'
								: 'border-border text-muted-foreground hover:text-foreground'}"
						>{scope}</button>
					{/each}
				</div>
				<Button size="sm" variant="outline" onclick={createToken}><KeyRound size={13} /> Create</Button>
			</div>
			<div class="mt-3 divide-y divide-border/50">
				{#each tokens as token (token.id)}
					<div class="flex items-center justify-between py-2">
						<div>
							<p class="text-xs">{token.name} <span class="font-mono text-[10px] text-muted-foreground">{token.prefix}…</span></p>
							<p class="text-[10px] text-muted-foreground">{token.scopes.join(', ')}</p>
						</div>
						<Button variant="ghost" size="icon" onclick={() => deleteToken(token.id)} title="Revoke">
							<Trash2 size={13} />
						</Button>
					</div>
				{:else}
					<p class="py-2 text-xs text-muted-foreground">No tokens for this project.</p>
				{/each}
			</div>
		</Card>

		<Card
			title="Import"
			description="Read scalars from TensorBoard event files on this host. The path is a file or a directory to walk; points already present are skipped."
		>
			<div class="flex flex-wrap items-end gap-2">
				<div class="w-36">
					<Label for="irun">Run key</Label>
					<Input id="irun" bind:value={importRun} class="h-8" placeholder={profile?.placeholders?.import_run ?? 'run-1'} />
				</div>
				<div class="flex-1">
					<Label for="ipath">Event directory</Label>
					<Input id="ipath" bind:value={importPath} class="h-8" placeholder="/data/runs/run-a/tb" />
				</div>
				<Button size="sm" variant="outline" onclick={importTensorboard}>Import</Button>
				<Button size="sm" variant="ghost" href={`/p/${project.slug}/files`}>Upload to workspace</Button>
			</div>
			{#if importMsg}
				<p class="mt-2 text-[11px] text-muted-foreground">{importMsg}</p>
			{/if}
		</Card>

		<Card
			title="Alerts"
			description="Channels are shared by the whole server and managed in Admin → Alert channels. A notify decision sends one message to every one of them."
		>
			<div class="flex flex-wrap items-center gap-2">
				{#each configuredAlerts as channel (channel.name + channel.type)}
					<Badge tone="info">{channel.name} · {channel.type}</Badge>
				{:else}
					<p class="text-xs text-muted-foreground">No channels configured yet.</p>
				{/each}
				<Button
					size="sm"
					variant="outline"
					class="ms-auto"
					onclick={testAlert}
					disabled={alertTesting || !configuredAlerts.length}
				>
					<BellRing size={12} /> {alertTesting ? 'Sending…' : 'Send test alert'}
				</Button>
			</div>
			{#if alertMsg}
				<p class="mt-2 whitespace-pre-wrap text-[11px] text-muted-foreground">{alertMsg}</p>
			{/if}
			{#if deliveries.length}
				<p class="mt-3 text-[10px] uppercase tracking-wide text-muted-foreground">Last attempts</p>
				<div class="mt-1 divide-y divide-border/40">
					{#each deliveries as row (row.id)}
						<div class="flex items-baseline gap-2 py-1.5">
							<Badge tone={row.status === 'sent' ? 'success' : 'danger'}>{row.status}</Badge>
							<p class="min-w-0 flex-1 truncate text-[11px]">{row.text}</p>
							<p class="shrink-0 font-mono text-[10px] text-muted-foreground">{row.target.slice(0, 40)}</p>
						</div>
					{/each}
				</div>
			{/if}
		</Card>

		<Card title="SDK & API Snippet" description="Ready-to-paste logging snippet for this project.">
			<div class="space-y-3">
				<div class="flex items-center justify-between gap-2">
					<div class="flex rounded border border-border bg-background p-0.5 text-xs">
						<button
							type="button"
							class="rounded px-2.5 py-1 transition {snippetLang === 'python' ? 'bg-muted font-medium text-foreground' : 'text-muted-foreground'}"
							onclick={() => (snippetLang = 'python')}
						>
							Python (STM SDK)
						</button>
						<button
							type="button"
							class="rounded px-2.5 py-1 transition {snippetLang === 'curl' ? 'bg-muted font-medium text-foreground' : 'text-muted-foreground'}"
							onclick={() => (snippetLang = 'curl')}
						>
							cURL (REST API)
						</button>
					</div>
					<Button
						variant="outline"
						size="sm"
						onclick={async () => {
							await copyText(snippetCode);
							toast.success('Snippet copied');
						}}
					>
						<Copy size={13} /> Copy
					</Button>
				</div>
				<pre class="overflow-x-auto rounded-md border border-border bg-background/70 p-3 font-mono text-[11px] leading-relaxed text-foreground/90">{snippetCode}</pre>
			</div>
		</Card>

		<Card title="Danger zone" description="Archiving hides the project and stops the watcher. Rows stay in the database.">
			<Button variant="destructive" size="sm" onclick={archive}><Trash2 size={13} /> Archive project</Button>
		</Card>
	{:else}
		<p class="text-sm text-muted-foreground">Loading…</p>
	{/if}
</div>

<Dialog bind:open={tokenOpen} title="Copy this token now" description="It is shown once. The server stores only its hash.">
	<div class="space-y-3">
		<pre class="overflow-x-auto rounded-md border border-border bg-background p-3 font-mono text-[11px]">{tokenPlain}</pre>
		<div class="flex justify-end gap-2">
			<Button variant="outline" onclick={() => copy(tokenPlain)}>{#if copied}<Check size={13} /> Copied{:else}<Copy size={13} /> Copy{/if}</Button>
			<Button onclick={() => (tokenOpen = false)}>Done</Button>
		</div>
	</div>
</Dialog>