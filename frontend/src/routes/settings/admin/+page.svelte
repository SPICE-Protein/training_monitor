<script lang="ts">
	import { goto } from '$app/navigation';
	import { api, apiErrorMessage } from '#lib/api';
	import { labs } from '#lib/labs.svelte';
	import { session } from '#lib/session.svelte';
	import Badge from '#lib/components/ui/badge.svelte';
	import Button from '#lib/components/ui/button.svelte';
	import Card from '#lib/components/ui/card.svelte';
	import Dialog from '#lib/components/ui/dialog.svelte';
	import Input from '#lib/components/ui/input.svelte';
	import Label from '#lib/components/ui/label.svelte';
	import Select from '#lib/components/ui/select.svelte';
	import Textarea from '#lib/components/ui/textarea.svelte';
	import type {
		AdapterSchema, AdminUser, AlertChannel, AlertChannelType, Invite, Org
	} from '#lib/types';
	import { ago } from '#lib/utils';
	import {
		BellRing, Check, Copy, KeyRound, Mail, Pencil, Plus, RefreshCw, Trash2, Upload
	} from 'lucide-svelte';

	type AuditEvent = {
		id: number;
		user_id: string | null;
		user_email: string | null;
		action: string;
		target: string;
		detail: string;
		created_at: number;
	};

	let invites = $state<Invite[]>([]);
	let users = $state<AdminUser[]>([]);
	let audit = $state<AuditEvent[]>([]);
	let error = $state('');
	let busy = $state(false);

	let inviteEmail = $state('');
	let inviteNote = $state('');
	let ttlDays = $state('7');
	let createdCode = $state('');
	let createdEmail = $state('');
	let open = $state(false);
	let copied = $state(false);

	let orgDrafts = $state<Record<string, string>>({});
	let orgError = $state('');
	let orgNotice = $state('');
	let savingOrg = $state('');

	let plugins = $state<AdapterSchema[]>([]);
	let pluginDir = $state('');
	let pluginFile = $state('');
	let pluginSource = $state('');
	let pluginError = $state('');
	let pluginNotice = $state('');
	let installing = $state(false);

	let sshKey = $state('');
	let sshPath = $state('');
	let sshError = $state('');
	let sshNotice = $state('');
	let rotating = $state(false);
	let keyCopied = $state(false);
	let testHost = $state('');
	let testResult = $state('');
	let testing = $state(false);

	let smtp = $state({
		host: '',
		port: '587',
		security: 'starttls',
		user: '',
		sender: '',
		has_password: false,
		configured: false
	});
	let smtpPassword = $state('');
	let smtpTo = $state('');
	let smtpError = $state('');
	let smtpNotice = $state('');
	let smtpBusy = $state(false);
	let smtpTesting = $state(false);

	let alertChannels = $state<AlertChannel[]>([]);
	let alertCatalog = $state<AlertChannelType[]>([]);
	let alertDraft = $state({ id: '', name: '', type: 'webhook', values: {} as Record<string, string> });
	let alertError = $state('');
	let alertNotice = $state('');
	let alertBusy = $state(false);
	let alertTesting = $state('');

	const alertSpec = $derived(alertCatalog.find((item) => item.name === alertDraft.type));

	async function load() {
		try {
			const [i, u, a] = await Promise.all([
				api.get<{ invites: Invite[] }>('/api/v1/admin/invites'),
				api.get<{ users: AdminUser[] }>('/api/v1/admin/users'),
				api.get<{ events: AuditEvent[] }>('/api/v1/admin/audit?limit=100')
			]);
			invites = i.invites;
			users = u.users;
			audit = a.events;
		} catch (err) {
			error = apiErrorMessage(err);
		}
		await Promise.all([loadAdapters(), loadKey(), loadSmtp(), loadAlerts()]);
	}

	async function loadSmtp() {
		try {
			smtp = await api.get('/api/v1/admin/smtp');
		} catch (err) {
			smtpError = apiErrorMessage(err);
		}
	}

	async function loadAlerts() {
		try {
			const out = await api.get<{ channels: AlertChannel[]; catalog: AlertChannelType[] }>(
				'/api/v1/admin/alerts'
			);
			alertChannels = out.channels;
			alertCatalog = out.catalog;
			if (out.catalog.length && !out.catalog.some((item) => item.name === alertDraft.type)) {
				alertDraft.type = out.catalog[0].name;
			}
		} catch (err) {
			alertError = apiErrorMessage(err);
		}
	}

	function chooseAlertType(type: string) {
		alertDraft.type = type;
		alertDraft.values = {};
	}

	function editAlert(channel: AlertChannel) {
		const spec = alertCatalog.find((item) => item.name === channel.type);
		alertDraft = {
			id: channel.id,
			name: channel.name,
			type: channel.type,
			values: Object.fromEntries(
				(spec?.fields ?? []).map((field) => [field.name, String(channel[field.name] ?? '')])
			)
		};
		alertError = '';
		alertNotice = '';
	}

	function resetAlertDraft() {
		alertDraft = { id: '', name: '', type: alertDraft.type, values: {} };
	}

	async function saveAlert() {
		const spec = alertSpec;
		if (!spec) return;
		const missing = spec.fields.find(
			(field) => field.required && !(alertDraft.values[field.name] ?? '').trim()
		);
		if (missing) {
			alertError = `${missing.label} is required.`;
			return;
		}
		alertBusy = true;
		alertError = '';
		alertNotice = '';
		const payload = {
			name: alertDraft.name.trim() || spec.label,
			type: alertDraft.type,
			...alertDraft.values
		};
		try {
			if (alertDraft.id) {
				await api.put(`/api/v1/admin/alerts/${alertDraft.id}`, payload);
				alertNotice = 'Channel updated.';
			} else {
				await api.post('/api/v1/admin/alerts', payload);
				alertNotice = 'Channel added. Every alert now reaches it.';
			}
			resetAlertDraft();
			await loadAlerts();
		} catch (err) {
			alertError = apiErrorMessage(err);
		} finally {
			alertBusy = false;
		}
	}

	async function removeAlert(id: string) {
		alertError = '';
		alertNotice = '';
		try {
			await api.del(`/api/v1/admin/alerts/${id}`);
			if (alertDraft.id === id) resetAlertDraft();
			await loadAlerts();
		} catch (err) {
			alertError = apiErrorMessage(err);
		}
	}

	async function testAlert(id: string) {
		alertTesting = id;
		alertError = '';
		alertNotice = '';
		try {
			await api.post(`/api/v1/admin/alerts/${id}/test`, {});
			alertNotice = 'Test alert delivered.';
		} catch (err) {
			alertError = apiErrorMessage(err);
		} finally {
			alertTesting = '';
		}
	}

	function alertSummary(channel: AlertChannel) {
		const text = String(channel.to || channel.url || channel.chat || '');
		return text.length > 70 ? text.slice(0, 70) + '…' : text;
	}

	async function saveSmtp() {
		smtpBusy = true;
		smtpError = '';
		smtpNotice = '';
		try {
			const payload = {
				host: smtp.host,
				port: Number(smtp.port) || 587,
				security: smtp.security,
				user: smtp.user,
				sender: smtp.sender,
				password: smtpPassword === '' ? null : smtpPassword
			};
			smtp = await api.put('/api/v1/admin/smtp', payload);
			smtpPassword = '';
			smtpNotice = 'Saved.';
		} catch (err) {
			smtpError = apiErrorMessage(err);
		} finally {
			smtpBusy = false;
		}
	}

	async function testSmtp() {
		if (!smtpTo.trim()) return;
		smtpTesting = true;
		smtpError = '';
		smtpNotice = '';
		try {
			await api.post('/api/v1/admin/smtp/test', { to: smtpTo.trim() });
			smtpNotice = `Test email sent to ${smtpTo.trim()}.`;
		} catch (err) {
			smtpError = apiErrorMessage(err);
		} finally {
			smtpTesting = false;
		}
	}

	async function loadAdapters() {
		try {
			const out = await api.get<{ directory: string; adapters: AdapterSchema[] }>(
				'/api/v1/admin/adapters'
			);
			plugins = out.adapters;
			pluginDir = out.directory;
		} catch (err) {
			pluginError = apiErrorMessage(err);
		}
	}

	async function loadKey() {
		try {
			const out = await api.get<{ public_key: string; path: string }>('/api/v1/admin/ssh');
			sshKey = out.public_key;
			sshPath = out.path;
		} catch (err) {
			sshError = apiErrorMessage(err);
		}
	}

	async function pickFile(event: Event) {
		const file = (event.currentTarget as HTMLInputElement).files?.[0];
		if (!file) return;
		pluginFile = file.name;
		pluginSource = await file.text();
		pluginError = '';
		pluginNotice = '';
	}

	async function installAdapter() {
		if (!pluginFile || !pluginSource.trim()) {
			pluginError = 'Choose a .py file first.';
			return;
		}
		installing = true;
		pluginError = '';
		pluginNotice = '';
		try {
			const out = await api.post<{ adapter: AdapterSchema }>('/api/v1/admin/adapters', {
				filename: pluginFile,
				source: pluginSource
			});
			pluginNotice = `Registered ${out.adapter.label}. It now appears in every project's adapter list.`;
			pluginFile = '';
			pluginSource = '';
			await loadAdapters();
		} catch (err) {
			pluginError = apiErrorMessage(err);
		} finally {
			installing = false;
		}
	}

	async function removeAdapter(name: string) {
		pluginError = '';
		pluginNotice = '';
		try {
			await api.del(`/api/v1/admin/adapters/${name}`);
			await loadAdapters();
		} catch (err) {
			pluginError = apiErrorMessage(err);
		}
	}

	async function copyKey() {
		keyCopied = await navigator.clipboard
			.writeText(sshKey)
			.then(() => true)
			.catch(() => false);
		setTimeout(() => (keyCopied = false), 1200);
	}

	async function rotateKey() {
		if (!confirm('Rotate the monitor key? Login nodes that know the old key stop accepting it.')) return;
		rotating = true;
		sshError = '';
		sshNotice = '';
		try {
			const out = await api.post<{ public_key: string }>('/api/v1/admin/ssh/rotate', {});
			sshKey = out.public_key;
			sshNotice = 'New key generated. Install the public key on every login node again.';
		} catch (err) {
			sshError = apiErrorMessage(err);
		} finally {
			rotating = false;
		}
	}

	async function testLogin() {
		if (!testHost.trim()) return;
		testing = true;
		testResult = '';
		try {
			const out = await api.post<{ ok: boolean; detail: string }>('/api/v1/admin/ssh/test', {
				host: testHost.trim()
			});
			testResult = `${out.ok ? 'OK' : 'Failed'}: ${out.detail}`;
		} catch (err) {
			testResult = apiErrorMessage(err);
		} finally {
			testing = false;
		}
	}

	$effect(() => {
		if (session.ready && !session.user?.is_admin) {
			goto('/settings', { replaceState: true });
			return;
		}
		labs.load();
		load();
	});

	async function renameOrg(org: Org) {
		const name = (orgDrafts[org.id] ?? org.name).trim();
		if (!name) {
			orgError = 'Lab name cannot be empty.';
			return;
		}
		savingOrg = org.id;
		orgError = '';
		orgNotice = '';
		try {
			const out = await api.patch<Org>(`/api/v1/orgs/${org.id}`, { name });
			labs.set(out);
			orgDrafts[org.id] = out.name;
			orgNotice = 'Saved.';
		} catch (err) {
			orgError = apiErrorMessage(err);
		} finally {
			savingOrg = '';
		}
	}

	async function create() {
		busy = true;
		error = '';
		try {
			const out = await api.post<{ id: string; code: string }>('/api/v1/admin/invites', {
				email: inviteEmail.trim() || null,
				note: inviteNote.trim(),
				ttl_days: ttlDays === '' ? 0 : Number(ttlDays)
			});
			createdCode = out.code;
			createdEmail = inviteEmail.trim();
			open = true;
			inviteEmail = '';
			inviteNote = '';
			await load();
		} catch (err) {
			error = apiErrorMessage(err);
		} finally {
			busy = false;
		}
	}

	async function revoke(id: string) {
		try {
			await api.del(`/api/v1/admin/invites/${id}`);
			await load();
		} catch (err) {
			error = apiErrorMessage(err);
		}
	}

	async function copy() {
		copied = await navigator.clipboard
			.writeText(createdCode)
			.then(() => true)
			.catch(() => false);
		setTimeout(() => (copied = false), 1200);
	}

	const tones: Record<Invite['status'], 'warning' | 'success' | 'muted' | 'danger'> = {
		pending: 'warning',
		used: 'success',
		expired: 'muted',
		revoked: 'danger'
	};

	function expiry(invite: Invite) {
		if (!invite.expires_at) return 'never expires';
		const left = invite.expires_at - Date.now() / 1000;
		return left <= 0 ? 'expired' : `expires in ${Math.ceil(left / 86400)}d`;
	}
</script>

<svelte:head><title>Admin · SPICE Monitor</title></svelte:head>

<div class="space-y-4">
	<header>
		<h2 class="text-sm font-semibold">Admin</h2>
		<p class="mt-1 text-xs text-muted-foreground">
			Accounts are invitation-only. A code registers exactly one person, then it is spent.
		</p>
	</header>

	{#if error}
		<p class="rounded-md border border-destructive/30 bg-destructive/10 px-3 py-2 text-xs text-destructive">{error}</p>
	{/if}

	<Card title="Lab" description="The name at the top of the sidebar. The slug stays fixed.">
		{#each labs.orgs as org (org.id)}
			<form
				class="flex flex-wrap items-end gap-2"
				onsubmit={(e) => {
					e.preventDefault();
					renameOrg(org);
				}}
			>
				<div class="min-w-0 flex-1">
					<Label for={`lab-${org.id}`}>Name</Label>
					<Input
						id={`lab-${org.id}`}
						value={orgDrafts[org.id] ?? org.name}
						oninput={(e) => (orgDrafts[org.id] = (e.currentTarget as HTMLInputElement).value)}
					/>
				</div>
				<p class="pb-2 font-mono text-[10px] text-muted-foreground">{org.slug}</p>
				<Button type="submit" variant="outline" disabled={savingOrg === org.id}>
					{savingOrg === org.id ? 'Saving…' : 'Save'}
				</Button>
			</form>
		{:else}
			<p class="text-xs text-muted-foreground">No organisation yet. Create one with the CLI.</p>
		{/each}
		{#if orgError}<p class="mt-2 text-xs text-destructive">{orgError}</p>{/if}
		{#if orgNotice}<p class="mt-2 text-xs text-success">{orgNotice}</p>{/if}
	</Card>

	<Card
		title="Execution adapters"
		description="One Python file per adapter. It runs inside the server process, with the server's privileges, so only upload code you would run yourself."
	>
		<div class="grid gap-3 sm:grid-cols-[1fr_auto] sm:items-end">
			<div>
				<Label for="adapter-file">Adapter file</Label>
				<label
					class="flex h-9 cursor-pointer items-center gap-2 rounded-md border border-dashed border-input px-3 text-xs text-muted-foreground hover:border-brand/50 hover:text-foreground"
				>
					<Upload size={13} />
					{pluginFile || 'Choose a .py file'}
					<input id="adapter-file" type="file" accept=".py" class="hidden" onchange={pickFile} />
				</label>
			</div>
			<Button onclick={installAdapter} disabled={installing}>
				<Plus size={14} /> {installing ? 'Registering…' : 'Register adapter'}
			</Button>
		</div>
		<p class="mt-2 text-[11px] text-muted-foreground">
			The file defines <code class="font-mono">META</code> (name, label, description, fields) and an
			<code class="font-mono">Adapter</code> class with push, status, output, logs and cancel. Files live in
			<code class="font-mono">{pluginDir || '…'}</code>.
		</p>
		{#if pluginError}<p class="mt-2 text-xs text-destructive">{pluginError}</p>{/if}
		{#if pluginNotice}<p class="mt-2 text-xs text-success">{pluginNotice}</p>{/if}

		<div class="mt-3 divide-y divide-border/50 rounded-md border border-border">
			{#each plugins as plugin (plugin.name)}
				<div class="flex items-start justify-between gap-3 px-3 py-2">
					<div class="min-w-0">
						<div class="flex flex-wrap items-center gap-2">
							<p class="text-xs font-medium">{plugin.label}</p>
							<Badge tone="primary">{plugin.name}</Badge>
							{#if plugin.error}<Badge tone="danger">failed to load</Badge>{/if}
						</div>
						<p class="mt-0.5 text-[10px] text-muted-foreground">
							{plugin.file} · {plugin.fields.length} field{plugin.fields.length === 1 ? '' : 's'}
							{#if plugin.description} · {plugin.description}{/if}
						</p>
						{#if plugin.error}
							<p class="mt-1 text-[10px] text-destructive">{plugin.error}</p>
						{/if}
					</div>
					<Button variant="ghost" size="icon" title="Remove" onclick={() => removeAdapter(plugin.name)}>
						<Trash2 size={13} />
					</Button>
				</div>
			{:else}
				<p class="px-3 py-4 text-xs text-muted-foreground">
					No custom adapters. Built-in ones are Python, Local process, Slurm cluster and Kaggle kernels.
				</p>
			{/each}
		</div>
	</Card>

	<Card
		title="Cluster SSH key"
		description="Slurm projects reach their login node with this key instead of your personal one. Add the public half to the remote user's authorized_keys."
	>
		<pre class="overflow-x-auto whitespace-pre-wrap break-all rounded-md border border-border bg-background p-3 font-mono text-[10px] leading-relaxed">{sshKey || 'Generating…'}</pre>
		<p class="mt-2 font-mono text-[10px] text-muted-foreground">{sshPath}</p>
		<div class="mt-3 flex flex-wrap items-center gap-2">
			<Button variant="outline" onclick={copyKey} disabled={!sshKey}>
				{#if keyCopied}<Check size={13} /> Copied{:else}<Copy size={13} /> Copy public key{/if}
			</Button>
			<Button variant="outline" onclick={rotateKey} disabled={rotating}>
				<RefreshCw size={13} /> {rotating ? 'Rotating…' : 'Rotate'}
			</Button>
		</div>
		<hr class="my-4 border-border/60" />
		<form
			class="flex flex-wrap items-end gap-2"
			onsubmit={(event) => {
				event.preventDefault();
				testLogin();
			}}
		>
			<div class="min-w-0 flex-1">
				<Label for="ssh-host">Test a login node</Label>
				<Input id="ssh-host" bind:value={testHost} placeholder="user@cluster-login" />
			</div>
			<Button type="submit" variant="outline" disabled={testing || !testHost.trim()}>
				<KeyRound size={13} /> {testing ? 'Trying…' : 'Test login'}
			</Button>
		</form>
		{#if testResult}
			<p class="mt-2 whitespace-pre-wrap text-[11px] {testResult.startsWith('OK') ? 'text-success' : 'text-destructive'}">{testResult}</p>
		{/if}
		{#if sshError}<p class="mt-2 text-xs text-destructive">{sshError}</p>{/if}
		{#if sshNotice}<p class="mt-2 text-xs text-success">{sshNotice}</p>{/if}
	</Card>

	<Card
		title="Alert channels"
		description="Configured once for the whole server. Every notify decision sends one message to each channel below."
	>
		<div class="space-y-3 rounded-md border border-border bg-background/40 p-3">
			<div class="grid gap-3 sm:grid-cols-3">
				<div>
					<Label for="achan-name">Label</Label>
					<Input id="achan-name" bind:value={alertDraft.name} placeholder="Ops email" />
				</div>
				<div>
					<Label for="achan-type">Type</Label>
					<Select
						id="achan-type"
						value={alertDraft.type}
						onchange={(event) => chooseAlertType((event.currentTarget as HTMLSelectElement).value)}
					>
						{#each alertCatalog as item (item.name)}
							<option value={item.name}>{item.label}</option>
						{/each}
					</Select>
				</div>
				<div class="flex items-end">
					<Button onclick={saveAlert} disabled={alertBusy}>
						<Plus size={14} />
						{alertDraft.id ? 'Save changes' : 'Add channel'}
					</Button>
				</div>
			</div>
			{#if alertSpec}
				<p class="text-[11px] text-muted-foreground">{alertSpec.description}</p>
				<div class="grid gap-3 sm:grid-cols-2">
					{#each alertSpec.fields as field (field.name)}
						<div class={field.multiline ? 'sm:col-span-2' : ''}>
							<Label for={`achan-${field.name}`}>
								{field.label}{field.required ? '' : ' (optional)'}
							</Label>
							{#if field.multiline}
								<Textarea
									id={`achan-${field.name}`}
									rows={2}
									value={alertDraft.values[field.name] ?? ''}
									placeholder={field.placeholder ?? ''}
									oninput={(event) =>
										(alertDraft.values[field.name] = (event.currentTarget as HTMLTextAreaElement).value)}
								/>
							{:else}
								<Input
									id={`achan-${field.name}`}
									value={alertDraft.values[field.name] ?? ''}
									placeholder={field.placeholder ?? ''}
									oninput={(event) =>
										(alertDraft.values[field.name] = (event.currentTarget as HTMLInputElement).value)}
								/>
							{/if}
							{#if field.help}
								<p class="mt-1 text-[10px] text-muted-foreground">{field.help}</p>
							{/if}
						</div>
					{/each}
				</div>
			{/if}
			{#if alertDraft.id}
				<Button variant="ghost" size="sm" onclick={resetAlertDraft}>Cancel edit</Button>
			{/if}
		</div>
		{#if alertError}<p class="mt-2 text-xs text-destructive">{alertError}</p>{/if}
		{#if alertNotice}<p class="mt-2 text-xs text-success">{alertNotice}</p>{/if}

		<div class="mt-3 divide-y divide-border/50 rounded-md border border-border">
			{#each alertChannels as channel (channel.id)}
				<div class="flex items-start justify-between gap-3 px-3 py-2">
					<div class="min-w-0">
						<div class="flex flex-wrap items-center gap-2">
							<p class="text-xs font-medium">{channel.name}</p>
							<Badge tone="primary">
								{alertCatalog.find((item) => item.name === channel.type)?.label ?? channel.type}
							</Badge>
						</div>
						<p class="truncate font-mono text-[10px] text-muted-foreground">{alertSummary(channel)}</p>
					</div>
					<div class="flex shrink-0 items-center gap-1">
						<Button variant="ghost" size="sm" onclick={() => testAlert(channel.id)}
							disabled={alertTesting === channel.id}>
							{alertTesting === channel.id ? 'Sending…' : 'Test'}
						</Button>
						<Button variant="ghost" size="icon" title="Edit" onclick={() => editAlert(channel)}>
							<Pencil size={13} />
						</Button>
						<Button variant="ghost" size="icon" title="Remove" onclick={() => removeAlert(channel.id)}>
							<Trash2 size={13} />
						</Button>
					</div>
				</div>
			{:else}
				<p class="px-3 py-4 text-xs text-muted-foreground">
					No channels yet. Until one exists, a notify decision records nothing.
				</p>
			{/each}
		</div>
	</Card>

	<Card
		title="Email (SMTP)"
		description="One relay for every email channel. The password is stored on this host and never returned by the API."
	>
		<div class="grid gap-3 sm:grid-cols-2">
			<div>
				<Label for="smtp-host">Host</Label>
				<Input id="smtp-host" bind:value={smtp.host} placeholder="smtp.example.org" />
			</div>
			<div class="grid grid-cols-2 gap-3">
				<div>
					<Label for="smtp-port">Port</Label>
					<Input id="smtp-port" type="number" bind:value={smtp.port} />
				</div>
				<div>
					<Label for="smtp-security">Security</Label>
					<Select id="smtp-security" bind:value={smtp.security}>
						<option value="starttls">STARTTLS</option>
						<option value="ssl">SSL</option>
						<option value="none">None</option>
					</Select>
				</div>
			</div>
			<div>
				<Label for="smtp-user">Username</Label>
				<Input id="smtp-user" bind:value={smtp.user} placeholder="optional" />
			</div>
			<div>
				<Label for="smtp-password">Password</Label>
				<Input
					id="smtp-password"
					type="password"
					bind:value={smtpPassword}
					placeholder={smtp.has_password ? 'saved — leave blank to keep' : 'SMTP password'}
				/>
			</div>
			<div class="sm:col-span-2">
				<Label for="smtp-sender">From address</Label>
				<Input id="smtp-sender" bind:value={smtp.sender} placeholder="monitor@lab.org" />
			</div>
		</div>
		<div class="mt-3 flex flex-wrap items-center justify-between gap-2">
			{#if smtp.configured}<Badge tone="success">configured</Badge>{:else}<span></span>{/if}
			<Button variant="outline" onclick={saveSmtp} disabled={smtpBusy}>
				<Mail size={13} /> {smtpBusy ? 'Saving…' : 'Save SMTP'}
			</Button>
		</div>
		<hr class="my-4 border-border/60" />
		<form
			class="flex flex-wrap items-end gap-2"
			onsubmit={(event) => {
				event.preventDefault();
				testSmtp();
			}}
		>
			<div class="min-w-0 flex-1">
				<Label for="smtp-to">Send a test email to</Label>
				<Input id="smtp-to" bind:value={smtpTo} placeholder="you@lab.org" />
			</div>
			<Button type="submit" variant="outline" disabled={smtpTesting || !smtpTo.trim()}>
				<BellRing size={13} /> {smtpTesting ? 'Sending…' : 'Test email'}
			</Button>
		</form>
		{#if smtpError}<p class="mt-2 text-xs text-destructive">{smtpError}</p>{/if}
		{#if smtpNotice}<p class="mt-2 text-xs text-success">{smtpNotice}</p>{/if}
	</Card>

	<Card title="Invite someone" description="The code is shown once; only its hash and prefix are stored.">
		<div class="grid gap-3 sm:grid-cols-3">
			<div>
				<Label for="iemail">Email (optional)</Label>
				<Input id="iemail" type="email" bind:value={inviteEmail} placeholder="bound to one address" />
			</div>
			<div>
				<Label for="inote">Note (optional)</Label>
				<Input id="inote" bind:value={inviteNote} placeholder="who is this for" />
			</div>
			<div>
				<Label for="ittl">Expires in (days, 0 = never)</Label>
				<Input id="ittl" type="number" bind:value={ttlDays} />
			</div>
		</div>
		<div class="mt-3 flex justify-end">
			<Button onclick={create} disabled={busy}><Plus size={14} /> Create invite</Button>
		</div>
	</Card>

	<Card title={`Invitations (${invites.length})`} padded={false}>
		<div class="divide-y divide-border/50">
			{#each invites as invite (invite.id)}
				<div class="flex items-start justify-between gap-3 px-4 py-2.5">
					<div class="min-w-0">
						<div class="flex flex-wrap items-center gap-2">
							<p class="font-mono text-[11px]">spice_inv_{invite.prefix}…</p>
							<Badge tone={tones[invite.status]}>{invite.status}</Badge>
							{#if invite.email}<Badge tone="info">{invite.email}</Badge>{/if}
						</div>
						<p class="mt-0.5 text-[10px] text-muted-foreground">
							{invite.note ? `${invite.note} · ` : ''}issued by {invite.created_by_email ?? '—'} {ago(invite.created_at)} · {expiry(invite)}
							{#if invite.used_by_email} · used by {invite.used_by_email}{/if}
						</p>
					</div>
					{#if invite.status === 'pending'}
						<Button variant="ghost" size="icon" onclick={() => revoke(invite.id)} title="Revoke">
							<Trash2 size={13} />
						</Button>
					{/if}
				</div>
			{:else}
				<p class="px-4 py-6 text-xs text-muted-foreground">No invitations yet.</p>
			{/each}
		</div>
	</Card>

	<Card title={`Accounts (${users.length})`} description="Promote or demote with the spice-monitor CLI." padded={false}>
		<div class="divide-y divide-border/50">
			{#each users as user (user.id)}
				<div class="flex flex-wrap items-center justify-between gap-x-3 gap-y-1 px-4 py-2.5">
					<div class="min-w-0">
						<div class="flex items-center gap-2">
							<p class="truncate text-xs font-medium">{user.name || user.email}</p>
							{#if user.is_admin}<Badge tone="primary">Admin</Badge>{/if}
						</div>
						<p class="truncate font-mono text-[10px] text-muted-foreground">{user.email}</p>
					</div>
					<p class="text-[10px] text-muted-foreground">
						joined {ago(user.created_at)} · last sign-in {user.last_login_at ? ago(user.last_login_at) : 'never'}
					</p>
				</div>
			{:else}
				<p class="px-4 py-6 text-xs text-muted-foreground">No accounts.</p>
			{/each}
		</div>
	</Card>

	<Card title={`Audit (${audit.length})`} description="Written in the same transaction as the change. Newest first." padded={false}>
		<div class="max-h-96 overflow-auto">
			<table class="w-full text-left text-xs">
				<thead class="sticky top-0 border-b border-border bg-card text-[11px] text-muted-foreground">
					<tr>
						<th class="px-4 py-2 font-medium">When</th>
						<th class="px-3 py-2 font-medium">Who</th>
						<th class="px-3 py-2 font-medium">Action</th>
						<th class="px-3 py-2 font-medium">Target</th>
						<th class="px-3 py-2 font-medium">Detail</th>
					</tr>
				</thead>
				<tbody>
					{#each audit as event (event.id)}
						<tr class="border-b border-border/40 last:border-0">
							<td class="whitespace-nowrap px-4 py-2 text-muted-foreground">{ago(event.created_at)}</td>
							<td class="px-3 py-2 text-muted-foreground">{event.user_email || 'system'}</td>
							<td class="px-3 py-2 font-mono text-[11px]">{event.action}</td>
							<td class="px-3 py-2 font-mono text-[10px] text-muted-foreground">{event.target}</td>
							<td class="max-w-72 truncate px-3 py-2 font-mono text-[10px] text-muted-foreground">{event.detail}</td>
						</tr>
					{:else}
						<tr><td colspan="5" class="px-4 py-6 text-muted-foreground">No events yet.</td></tr>
					{/each}
				</tbody>
			</table>
		</div>
	</Card>
</div>

<Dialog
	bind:open={open}
	title="Copy this invite code now"
	description={createdEmail
		? `Bound to ${createdEmail}. It cannot be shown again.`
		: 'It cannot be shown again. Send it to one person.'}
>
	<pre class="overflow-x-auto rounded-md border border-border bg-background p-3 font-mono text-[11px]">{createdCode}</pre>
	<p class="mt-2 text-[10px] text-muted-foreground">
		The recipient opens <code class="font-mono">/register</code> and enters this code.
	</p>
	<div class="mt-3 flex justify-end gap-2">
		<Button variant="outline" onclick={copy}>
			{#if copied}<Check size={13} /> Copied{:else}<Copy size={13} /> Copy{/if}
		</Button>
		<Button onclick={() => (open = false)}>Done</Button>
	</div>
</Dialog>