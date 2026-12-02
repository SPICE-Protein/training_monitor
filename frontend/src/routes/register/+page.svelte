<script lang="ts">
	import { goto } from '$app/navigation';
	import { page } from '$app/state';
	import { api, apiErrorMessage } from '#lib/api';
	import Button from '#lib/components/ui/button.svelte';
	import Input from '#lib/components/ui/input.svelte';
	import Label from '#lib/components/ui/label.svelte';
	import { session } from '#lib/session.svelte';
	import type { User } from '#lib/types';
	import { FlaskConical } from 'lucide-svelte';

	let code = $state('');
	let name = $state('');
	let email = $state('');
	let password = $state('');
	let error = $state('');
	let busy = $state(false);

	async function submit(e: SubmitEvent) {
		e.preventDefault();
		busy = true;
		error = '';
		try {
			const out = await api.post<{ user: User }>('/api/v1/auth/register', {
				code: code.trim(),
				name,
				email,
				password
			});
			session.set(out.user);
			goto(page.url.searchParams.get('next') || '/', { replaceState: true });
		} catch (err) {
			error = apiErrorMessage(err);
		} finally {
			busy = false;
		}
	}
</script>

<svelte:head><title>Create account · SPICE Monitor</title></svelte:head>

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
				Accounts open by invitation only.
			</h1>
			<p class="mt-4 text-sm leading-relaxed text-muted-foreground">
				An administrator issues a single-use code, bound to your address if they chose one. The code is spent the moment this account exists.
			</p>
		</div>
		<p class="text-xs text-muted-foreground/60">Self-hosted. Your data stays on your server.</p>
	</div>

	<div class="flex items-center justify-center p-6">
		<form onsubmit={submit} class="w-full max-w-sm">
			<h2 class="text-xl font-semibold">Create account</h2>
			<p class="mt-1 text-sm text-muted-foreground">Enter the invite code an administrator gave you.</p>

			<div class="mt-6 space-y-4">
				<div>
					<Label for="code">Invite code</Label>
					<Input id="code" bind:value={code} autocomplete="one-time-code" placeholder="spice_inv_…" required />
				</div>
				<div>
					<Label for="name">Name</Label>
					<Input id="name" bind:value={name} autocomplete="name" placeholder="Ada" />
				</div>
				<div>
					<Label for="email">Email</Label>
					<Input id="email" type="email" bind:value={email} autocomplete="username" placeholder="you@lab.org" required />
				</div>
				<div>
					<Label for="password">Password</Label>
					<Input id="password" type="password" bind:value={password} autocomplete="new-password" minlength={8} required />
					<p class="mt-1 text-[10px] text-muted-foreground">At least 8 characters.</p>
				</div>
			</div>

			{#if error}
				<p class="mt-4 rounded-md border border-destructive/30 bg-destructive/10 px-3 py-2 text-xs text-destructive">{error}</p>
			{/if}

			<Button class="mt-6 w-full" size="lg" type="submit" disabled={busy}>
				{busy ? 'Creating account…' : 'Create account'}
			</Button>
			<p class="mt-6 text-center text-xs text-muted-foreground">
				Already have an account? <a class="text-brand hover:underline" href="/login">Sign in</a>
			</p>
		</form>
	</div>
</div>