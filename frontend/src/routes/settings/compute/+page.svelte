<script lang="ts">
	import { goto } from '$app/navigation';
	import { api, apiErrorMessage } from '#lib/api';
	import { session } from '#lib/session.svelte';
	import Badge from '#lib/components/ui/badge.svelte';
	import Button from '#lib/components/ui/button.svelte';
	import Card from '#lib/components/ui/card.svelte';
	import Input from '#lib/components/ui/input.svelte';
	import Label from '#lib/components/ui/label.svelte';
	import Textarea from '#lib/components/ui/textarea.svelte';
	import type { ComputeAccount } from '#lib/types';
	import {
		Check,
		Cloud,
		ExternalLink,
		KeyRound,
		Plus,
		RefreshCw,
		Star,
		Trash2
	} from 'lucide-svelte';

	type Provider = 'kaggle' | 'colab';
	type KaggleMode = 'login' | 'token' | 'key';
	type ColabMode = 'login' | 'adc';
	type Login = { state: string; url: string };

	let accounts = $state<ComputeAccount[]>([]);
	let error = $state('');
	let notice = $state('');
	let busy = $state(false);
	let checking = $state<Record<string, boolean>>({});

	let provider = $state<Provider>('kaggle');
	let kaggleMode = $state<KaggleMode>('login');
	let colabMode = $state<ColabMode>('login');
	let label = $state('');
	let secret = $state('');
	let code = $state('');
	let quotaProject = $state('');
	let login = $state<Login | null>(null);
	let pollTimer: ReturnType<typeof setInterval> | null = null;

	const kinds: Record<string, string> = {
		oauth: 'sign-in',
		adc: 'ADC file',
		token: 'API token',
		key: 'kaggle.json'
	};

	function stopPolling() {
		if (pollTimer) clearInterval(pollTimer);
		pollTimer = null;
	}

	function resetForm() {
		stopPolling();
		secret = '';
		code = '';
		label = '';
		quotaProject = '';
		login = null;
	}

	async function load() {
		try {
			const out = await api.get<{ accounts: ComputeAccount[] }>(
				'/api/v1/admin/compute/accounts'
			);
			accounts = out.accounts;
		} catch (err) {
			error = apiErrorMessage(err);
		}
	}

	async function addAccount(kind: string) {
		busy = true;
		error = '';
		notice = '';
		try {
			const out = await api.post<{ account: ComputeAccount; check?: { ok: boolean; detail: string } }>(
				'/api/v1/admin/compute/accounts',
				{
					provider,
					label: label.trim(),
					kind,
					credentials: secret,
					quota_project: quotaProject.trim(),
					check: true
				}
			);
			notice = `Added ${out.account.label}.${out.check && !out.check.ok ? ` Check failed: ${out.check.detail}` : ''}`;
			resetForm();
			await load();
		} catch (err) {
			error = apiErrorMessage(err);
		} finally {
			busy = false;
		}
	}

	async function startLogin() {
		busy = true;
		error = '';
		notice = '';
		stopPolling();
		try {
			login = await api.post<Login>(
				`/api/v1/admin/compute/${provider}/login`,
				provider === 'colab' ? { quota_project: quotaProject.trim() } : {}
			);
			window.open(login.url, '_blank', 'noopener');
			if (provider === 'colab') startPolling();
		} catch (err) {
			error = apiErrorMessage(err);
		} finally {
			busy = false;
		}
	}

	function startPolling() {
		stopPolling();
		const state = login?.state;
		if (!state) return;
		pollTimer = setInterval(async () => {
			if (!login || login.state !== state || busy) return;
			try {
				const out = await api.get<{ status: string; detail?: string }>(
					`/api/v1/admin/compute/colab/login/${state}`
				);
				if (out.status === 'ready') {
					stopPolling();
					await finishLogin();
				} else if (out.status === 'error') {
					stopPolling();
					error = out.detail || 'Google refused the sign-in.';
					login = null;
				} else if (out.status === 'manual') {
					stopPolling();
				}
			} catch (err) {
				stopPolling();
				error = apiErrorMessage(err);
			}
		}, 1500);
	}

	async function finishLogin() {
		if (!login) return;
		if (provider === 'kaggle' && !code.trim()) return;
		busy = true;
		error = '';
		notice = '';
		try {
			const out = await api.post<{ account: ComputeAccount }>(
				`/api/v1/admin/compute/${provider}/login/${login.state}`,
				{
					code: code.trim(),
					label: label.trim(),
					quota_project: quotaProject.trim()
				}
			);
			notice = `Signed in as ${out.account.username || out.account.label}.`;
			resetForm();
			await load();
		} catch (err) {
			error = apiErrorMessage(err);
		} finally {
			busy = false;
		}
	}

	async function check(account: ComputeAccount) {
		checking[account.id] = true;
		error = '';
		notice = '';
		try {
			const out = await api.post<{ account: ComputeAccount; check: { ok: boolean; detail: string } }>(
				`/api/v1/admin/compute/accounts/${account.id}/check`
			);
			notice = `${account.label}: ${out.check.detail}`;
			await load();
		} catch (err) {
			error = apiErrorMessage(err);
		} finally {
			checking[account.id] = false;
		}
	}

	async function makeDefault(account: ComputeAccount) {
		error = '';
		try {
			await api.patch(`/api/v1/admin/compute/accounts/${account.id}`, {
				is_default: true
			});
			await load();
		} catch (err) {
			error = apiErrorMessage(err);
		}
	}

	async function remove(account: ComputeAccount) {
		if (!confirm(`Remove ${account.label}? The stored credentials are deleted.`)) return;
		error = '';
		try {
			await api.del(`/api/v1/admin/compute/accounts/${account.id}`);
			await load();
		} catch (err) {
			error = apiErrorMessage(err);
		}
	}

	async function readFile(event: Event) {
		const input = event.currentTarget as HTMLInputElement;
		const file = input.files?.[0];
		if (!file) return;
		secret = await file.text();
		input.value = '';
	}

	const statusTone = (account: ComputeAccount) =>
		account.last_status === 'ok' ? 'success' : account.last_status === 'error' ? 'danger' : 'muted';

	const when = (value: number | null) =>
		value ? new Date(value * 1000).toLocaleString() : 'never';

	let started = $state(false);
	$effect(() => {
		if (!session.ready) return;
		if (!session.user?.is_admin) {
			goto('/settings', { replaceState: true });
			return;
		}
		if (!started) {
			started = true;
			load();
		}
	});
</script>

<svelte:head><title>Compute accounts · SPICE Monitor</title></svelte:head>

<div class="space-y-4">
	<header>
		<h2 class="text-sm font-semibold">Compute accounts</h2>
		<p class="mt-1 text-xs text-muted-foreground">
			Logins for the platforms the executor places sessions on. Credentials stay on this host; the API
			returns only the account name and the result of the last check.
		</p>
	</header>

	<Card
		title="Stored accounts"
		description="A project uses its exec.account, or the provider's default."
	>
		{#if accounts.length === 0}
			<p class="text-xs text-muted-foreground">
				No accounts yet. Without one, Kaggle reads the server's own
				<code class="font-mono">~/.kaggle</code> and Colab reads its Application Default
				Credentials.
			</p>
		{:else}
			<div class="divide-y divide-border/60">
				{#each accounts as account (account.id)}
					<div class="flex flex-wrap items-center gap-2 py-3 first:pt-0 last:pb-0">
						<div class="flex min-w-0 flex-1 items-center gap-2">
							<Cloud size={14} class="shrink-0 text-muted-foreground" />
							<div class="min-w-0">
								<div class="flex flex-wrap items-center gap-1.5">
									<span class="truncate text-xs font-medium">{account.label}</span>
									{#if account.is_default}<Badge tone="primary">default</Badge>{/if}
									<Badge tone="muted">{account.provider}</Badge>
									<Badge tone={statusTone(account)}>{account.last_status}</Badge>
								</div>
								<p class="mt-0.5 truncate text-[11px] text-muted-foreground">
									{account.username || 'unknown user'}
									{#if account.kind}· {kinds[account.kind] ?? account.kind}{/if}
									· checked {when(account.last_checked_at)}
								</p>
								{#if account.last_error}
									<p class="mt-0.5 text-[11px] text-destructive">{account.last_error}</p>
								{/if}
							</div>
						</div>
						<div class="flex shrink-0 items-center gap-1">
							<Button
								variant="ghost"
								size="sm"
								title="Check this login"
								disabled={checking[account.id]}
								onclick={() => check(account)}
							>
								<RefreshCw size={12} class={checking[account.id] ? 'animate-spin' : ''} />
							</Button>
							{#if !account.is_default}
								<Button
									variant="ghost"
									size="sm"
									title="Use for this provider by default"
									onclick={() => makeDefault(account)}
								>
									<Star size={12} />
								</Button>
							{/if}
							<Button
								variant="ghost"
								size="sm"
								title="Remove the account and its stored credentials"
								onclick={() => remove(account)}
							>
								<Trash2 size={12} />
							</Button>
						</div>
					</div>
				{/each}
			</div>
		{/if}
	</Card>

	<Card
		title="Add an account"
		description="Kaggle signs in through the browser; Colab uses its official API with a Google sign-in or an ADC file."
	>
		<div class="flex gap-1 rounded-md border border-border p-0.5 text-xs">
			<button
				type="button"
				class="flex-1 rounded px-2 py-1 {provider === 'kaggle'
					? 'bg-muted font-medium text-foreground'
					: 'text-muted-foreground hover:text-foreground'}"
				onclick={() => {
					provider = 'kaggle';
					resetForm();
				}}
			>
				Kaggle
			</button>
			<button
				type="button"
				class="flex-1 rounded px-2 py-1 {provider === 'colab'
					? 'bg-muted font-medium text-foreground'
					: 'text-muted-foreground hover:text-foreground'}"
				onclick={() => {
					provider = 'colab';
					resetForm();
				}}
			>
				Google Colab
			</button>
		</div>

		{#if provider === 'kaggle'}
			<div class="mt-3 flex gap-1 text-[11px]">
				{#each [
					{ key: 'login', label: 'Sign in' },
					{ key: 'token', label: 'API token' },
					{ key: 'key', label: 'kaggle.json' }
				] as mode (mode.key)}
					<button
						type="button"
						class="rounded px-2 py-1 {kaggleMode === mode.key
							? 'bg-muted font-medium text-foreground'
							: 'text-muted-foreground hover:text-foreground'}"
						onclick={() => {
							kaggleMode = mode.key as KaggleMode;
							error = '';
							notice = '';
						}}
					>
						{mode.label}
					</button>
				{/each}
			</div>

			{#if kaggleMode === 'login'}
				<div class="mt-3 space-y-3">
					<p class="text-[11px] leading-relaxed text-muted-foreground">
						Kaggle completes the sign-in in your own browser and shows a verification code. Paste the
						code here; the monitor never asks for your password.
					</p>
					{#if !login}
						<Button variant="outline" onclick={startLogin} disabled={busy}>
							<ExternalLink size={13} /> {busy ? 'Opening…' : 'Open Kaggle sign-in'}
						</Button>
					{:else}
						<div class="rounded-md border border-border bg-muted/40 p-2 text-[11px]">
							<p class="text-muted-foreground">
								If the browser did not open, visit this link and sign in:
							</p>
							<a
								href={login.url}
								target="_blank"
								rel="noopener noreferrer"
								class="mt-1 block break-all font-mono text-[10px] text-brand hover:underline"
							>
								{login.url}
							</a>
						</div>
						<div class="grid gap-2 sm:grid-cols-[1fr_auto] sm:items-end">
							<div>
								<Label for="kaggle-code">Verification code</Label>
								<Input id="kaggle-code" bind:value={code} placeholder="code from the Kaggle page" />
							</div>
							<Button onclick={finishLogin} disabled={busy || !code.trim()}>
								<Check size={13} /> {busy ? 'Finishing…' : 'Finish sign-in'}
							</Button>
						</div>
					{/if}
				</div>
			{:else if kaggleMode === 'token'}
				<div class="mt-3 space-y-3">
					<p class="text-[11px] leading-relaxed text-muted-foreground">
						Create an API token at Kaggle → Settings → API → Create New Token. Copy the raw
						<code class="font-mono">KGAT_…</code> value; the file around it is not needed.
					</p>
					<Textarea bind:value={secret} rows={3} placeholder="KGAT_…" />
					<div class="flex flex-wrap items-center gap-2">
						<label class="text-[11px] text-muted-foreground">
							<input type="file" accept=".txt,.json" class="hidden" onchange={readFile} />
							<span class="cursor-pointer underline underline-offset-2 hover:text-foreground">
								Read a file instead
							</span>
						</label>
						<div class="ml-auto flex items-center gap-2">
							<Input bind:value={label} placeholder="Label (optional)" class="w-40" />
							<Button onclick={() => addAccount('token')} disabled={busy || !secret.trim()}>
								<Plus size={13} /> Add token
							</Button>
						</div>
					</div>
				</div>
			{:else}
				<div class="mt-3 space-y-3">
					<p class="text-[11px] leading-relaxed text-muted-foreground">
						Paste the contents of <code class="font-mono">kaggle.json</code> (the legacy username and
						key pair). It is stored with mode 600 in the monitor's data directory.
					</p>
					<Textarea bind:value={secret} rows={4} placeholder={'{"username": "…", "key": "…"}'} />
					<div class="flex flex-wrap items-center gap-2">
						<label class="text-[11px] text-muted-foreground">
							<input type="file" accept=".json" class="hidden" onchange={readFile} />
							<span class="cursor-pointer underline underline-offset-2 hover:text-foreground">
								Read kaggle.json
							</span>
						</label>
						<div class="ml-auto flex items-center gap-2">
							<Input bind:value={label} placeholder="Label (optional)" class="w-40" />
							<Button onclick={() => addAccount('key')} disabled={busy || !secret.trim()}>
								<Plus size={13} /> Add key
							</Button>
						</div>
					</div>
				</div>
			{/if}
		{:else}
			<div class="mt-3 flex gap-1 text-[11px]">
				{#each [
					{ key: 'login', label: 'Google sign-in' },
					{ key: 'adc', label: 'ADC file' }
				] as mode (mode.key)}
					<button
						type="button"
						class="rounded px-2 py-1 {colabMode === mode.key
							? 'bg-muted font-medium text-foreground'
							: 'text-muted-foreground hover:text-foreground'}"
						onclick={() => {
							colabMode = mode.key as ColabMode;
							resetForm();
						}}
					>
						{mode.label}
					</button>
				{/each}
			</div>

			<div class="mt-3 space-y-3">
				<p class="text-[11px] leading-relaxed text-muted-foreground">
					Colab's official API assigns runtimes to a signed-in person. The account needs a Google
					Cloud project with the
					<a
						href="https://console.cloud.google.com/apis/library/colaboratory.googleapis.com"
						target="_blank"
						rel="noopener noreferrer"
						class="text-brand hover:underline">Colab API enabled</a
					>; the project is sent as the quota project, and using the API on a free account stays
					free. Sign-in reuses the same public OAuth client as <code class="font-mono">gcloud</code>
					and the official Colab CLI, so there is no client to create.
				</p>
				<div>
					<Label for="colab-project">Google Cloud project id</Label>
					<Input
						id="colab-project"
						bind:value={quotaProject}
						placeholder="my-colab-project"
						autocomplete="off"
					/>
					<p class="mt-1 text-[10px] text-muted-foreground">
						Project id (not the display name); the Colab API must be enabled there.
					</p>
				</div>

				{#if colabMode === 'login'}
					<p class="text-[11px] leading-relaxed text-muted-foreground">
						Approve the request in the Google tab. The browser returns to a one-shot listener on
						this host, so this page finishes by itself. If the tab shows a connection error —
						the monitor is remote or in a container — copy the <code class="font-mono">code</code>
						parameter from its address bar and paste it below. The refresh token is stored with
						mode 600 on this host, and the monitor never sees your password.
					</p>
					{#if !login}
						<Button
							variant="outline"
							onclick={startLogin}
							disabled={busy || !quotaProject.trim()}
						>
							<ExternalLink size={13} /> {busy ? 'Opening…' : 'Open Google sign-in'}
						</Button>
					{:else}
						<div class="rounded-md border border-border bg-muted/40 p-2 text-[11px]">
							<p class="text-muted-foreground">
								If the browser did not open, visit this link and sign in:
							</p>
							<a
								href={login.url}
								target="_blank"
								rel="noopener noreferrer"
								class="mt-1 block break-all font-mono text-[10px] text-brand hover:underline"
							>
								{login.url}
							</a>
						</div>
						<p class="text-[11px] text-muted-foreground">
							Waiting for the browser to come back… this panel completes the sign-in on its own.
						</p>
						<div class="grid gap-2 sm:grid-cols-[1fr_auto] sm:items-end">
							<div>
								<Label for="colab-code">Code (only if the redirect did not connect)</Label>
								<Input id="colab-code" bind:value={code} placeholder="code from the address bar" />
							</div>
							<Button
								onclick={finishLogin}
								disabled={busy || !code.trim() || !quotaProject.trim()}
							>
								<Check size={13} /> {busy ? 'Finishing…' : 'Finish sign-in'}
							</Button>
						</div>
					{/if}
					<div class="flex items-center gap-2">
						<Input bind:value={label} placeholder="Label (optional)" class="w-48" />
					</div>
				{:else}
					<p class="text-[11px] leading-relaxed text-muted-foreground">
						Create the file with <code class="font-mono">gcloud auth application-default login</code>
						and the <code class="font-mono">colaboratory</code> scope (plus
						<code class="font-mono">openid</code> and
						<code class="font-mono">userinfo.email</code>, which the Colab session backend also
						needs), or paste any saved google-auth token JSON with a refresh token. The file's
						<code class="font-mono">quota_project_id</code> is used when the field above is empty.
						Service-account keys do not work: Colab assigns runtimes to people, not services.
					</p>
					<Textarea
						bind:value={secret}
						rows={5}
						placeholder={'{"type": "authorized_user", "refresh_token": "…", "quota_project_id": "…"}'}
					/>
					<div class="flex flex-wrap items-center gap-2">
						<label class="text-[11px] text-muted-foreground">
							<input type="file" accept=".json" class="hidden" onchange={readFile} />
							<span class="cursor-pointer underline underline-offset-2 hover:text-foreground">
								Read an ADC file
							</span>
						</label>
						<div class="ml-auto flex items-center gap-2">
							<Input bind:value={label} placeholder="Label (optional)" class="w-40" />
							<Button onclick={() => addAccount('adc')} disabled={busy || !secret.trim()}>
								<Plus size={13} /> Add Colab account
							</Button>
						</div>
					</div>
				{/if}
			</div>
		{/if}

		{#if error}<p class="mt-3 text-xs text-destructive">{error}</p>{/if}
		{#if notice}<p class="mt-3 text-xs text-success">{notice}</p>{/if}
	</Card>

	<Card title="How jobs pick an account" padded={false}>
		<div class="space-y-2 p-4 text-[11px] leading-relaxed text-muted-foreground">
			<p>
				The Kaggle adapter's <code class="font-mono">account</code> field accepts an account id or
				label. Leave it empty to use the provider default, which is the star-marked row above.
			</p>
			<p>
				Kaggle kernels read a real <code class="font-mono">~/.kaggle</code> inside the account
				directory, so the Kaggle CLI and the Python package agree. A Colab account stores its
				refresh token and quota project for the runtime launcher.
			</p>
			<p>
				<KeyRound size={11} class="inline" /> Secrets have no read route: they are written once,
				replaced in place and deleted with the account.
			</p>
		</div>
	</Card>
</div>
