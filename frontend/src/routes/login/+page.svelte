<script lang="ts">
	import { goto } from '$app/navigation';
	import { page } from '$app/state';
	import { api, apiErrorMessage } from '#lib/api';
	import Button from '#lib/components/ui/button.svelte';
	import Input from '#lib/components/ui/input.svelte';
	import Label from '#lib/components/ui/label.svelte';
	import { session } from '#lib/session.svelte';
	import type { User } from '#lib/types';
	import { FlaskConical, KeyRound } from 'lucide-svelte';
	import { onMount } from 'svelte';

	let email = $state('');
	let password = $state('');
	let error = $state('');
	let busy = $state(false);
	let sso = $state({ enabled: false, label: 'Single sign-on' });

	onMount(() => {
		api.get<{ enabled: boolean; label: string }>('/api/v1/auth/oidc/status')
			.then((out) => { sso = out; })
			.catch(() => {});
	});

	async function ssoLogin() {
		busy = true;
		error = '';
		try {
			const out = await api.get<{ url: string }>('/api/v1/auth/oidc/start');
			window.location.href = out.url;
		} catch (err) {
			error = apiErrorMessage(err);
			busy = false;
		}
	}

	async function submit(e: SubmitEvent) {
		e.preventDefault();
		busy = true;
		error = '';
		try {
			const out = await api.post<{ user: User }>('/api/v1/auth/login', { email, password });
			session.set(out.user);
			goto(page.url.searchParams.get('next') || '/', { replaceState: true });
		} catch (err) {
			error = apiErrorMessage(err);
		} finally {
			busy = false;
		}
	}
</script>

<svelte:head><title>Sign in · SPICE Monitor</title></svelte:head>

<div class="grid min-h-screen lg:grid-cols-[1.1fr_1fr]">
	<div class="hidden flex-col justify-between border-r border-border bg-card/40 p-10 lg:flex">
		<div class="flex items-center gap-2.5">
			<span class="grid h-9 w-9 place-items-center rounded-md bg-brand/15 text-brand">
				<FlaskConical size={18} />
			</span>
			<span class="text-sm font-semibold">SPICE Training Monitor</span>
		</div>
		<div class="max-w-md">
			<h1 class="text-3xl font-semibold leading-tight tracking-tight">
				Watch every lineage, from the first episode to the last checkpoint.
			</h1>
			<p class="mt-4 text-sm leading-relaxed text-muted-foreground">
				Live metrics, harvest decisions and a visual flow editor for post-training runs, across teams and projects.
			</p>
		</div>
		<p class="text-xs text-muted-foreground/60">Self-hosted. Your data stays on your server.</p>
	</div>

	<div class="flex items-center justify-center p-6">
		<form onsubmit={submit} class="w-full max-w-sm">
			<h2 class="text-xl font-semibold">Sign in</h2>
			<p class="mt-1 text-sm text-muted-foreground">Use the account an administrator created for you.</p>

			<div class="mt-6 space-y-4">
				<div>
					<Label for="email">Email</Label>
					<Input id="email" type="email" bind:value={email} autocomplete="username" placeholder="you@lab.org" required />
				</div>
				<div>
					<Label for="password">Password</Label>
					<Input id="password" type="password" bind:value={password} autocomplete="current-password" required />
				</div>
			</div>

			{#if error}
				<p class="mt-4 rounded-md border border-destructive/30 bg-destructive/10 px-3 py-2 text-xs text-destructive">{error}</p>
			{/if}

			<Button class="mt-6 w-full" size="lg" type="submit" disabled={busy}>
				{busy ? 'Signing in…' : 'Sign in'}
			</Button>
			{#if sso.enabled}
				<div class="my-4 flex items-center gap-3 text-[11px] text-muted-foreground">
					<span class="h-px flex-1 bg-border"></span>
					or
					<span class="h-px flex-1 bg-border"></span>
				</div>
				<Button class="w-full" size="lg" variant="outline" type="button" disabled={busy} onclick={ssoLogin}>
					<KeyRound size={15} />
					{sso.label}
				</Button>
			{/if}
			<p class="mt-6 text-center text-xs text-muted-foreground">
				No account? <a class="text-brand hover:underline" href="/register">Redeem an invite code</a>, or ask an admin for one.
			</p>
		</form>
	</div>
</div>