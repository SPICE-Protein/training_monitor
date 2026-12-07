<script lang="ts">
	import { onMount } from 'svelte';
	import { api, apiErrorMessage } from '#lib/api';
	import Badge from '#lib/components/ui/badge.svelte';
	import Button from '#lib/components/ui/button.svelte';
	import Card from '#lib/components/ui/card.svelte';
	import Input from '#lib/components/ui/input.svelte';
	import Label from '#lib/components/ui/label.svelte';
	import Select from '#lib/components/ui/select.svelte';
	import { HardDrive, Upload } from 'lucide-svelte';

	type StorageSettings = {
		backend: string;
		available: string[];
		s3: {
			bucket: string;
			prefix: string;
			region: string;
			endpoint: string;
			path_style: boolean;
			has_access_key: boolean;
			has_credentials: boolean;
		};
		hf: { repo_id: string; repo_type: string; prefix: string; has_token: boolean };
	};

	const LABELS: Record<string, string> = {
		local: 'Local disk',
		s3: 'S3-compatible',
		hf: 'Hugging Face'
	};

	let settings = $state<StorageSettings>({
		backend: 'local',
		available: ['local'],
		s3: {
			bucket: '',
			prefix: 'artifacts/',
			region: '',
			endpoint: '',
			path_style: true,
			has_access_key: false,
			has_credentials: false
		},
		hf: { repo_id: '', repo_type: 'dataset', prefix: 'artifacts/', has_token: false }
	});
	let accessKey = $state('');
	let secretKey = $state('');
	let token = $state('');
	let busy = $state(false);
	let testing = $state(false);
	let error = $state('');
	let notice = $state('');

	const missing = $derived(
		settings.backend !== 'local' && !settings.available.includes(settings.backend)
	);

	async function load() {
		try {
			settings = await api.get('/api/v1/admin/storage');
		} catch (err) {
			error = apiErrorMessage(err);
		}
	}

	async function save() {
		busy = true;
		error = '';
		notice = '';
		try {
			settings = await api.put('/api/v1/admin/storage', {
				backend: settings.backend,
				s3: {
					...settings.s3,
					access_key: accessKey,
					secret_key: secretKey === '' ? null : secretKey
				},
				hf: { ...settings.hf, token: token === '' ? null : token }
			});
			accessKey = '';
			secretKey = '';
			token = '';
			notice = 'Saved.';
		} catch (err) {
			error = apiErrorMessage(err);
		} finally {
			busy = false;
		}
	}

	async function test() {
		testing = true;
		error = '';
		notice = '';
		try {
			const out = await api.post<{ backend: string }>('/api/v1/admin/storage/test', {});
			notice = `Wrote and read a probe object on ${LABELS[out.backend] ?? out.backend}.`;
		} catch (err) {
			error = apiErrorMessage(err);
		} finally {
			testing = false;
		}
	}

	onMount(load);
</script>

<Card
	title="Artifact storage"
	description="Where new artifact bytes go. Old versions keep the backend named in their URI, so switching does not orphan them."
>
	<div class="grid gap-3 sm:grid-cols-2">
		<div>
			<Label for="storage-backend">Backend</Label>
			<Select id="storage-backend" bind:value={settings.backend}>
				{#each ['local', 's3', 'hf'] as backend (backend)}
					<option value={backend}>{LABELS[backend]}</option>
				{/each}
			</Select>
		</div>
		<div class="flex items-end pb-1.5">
			{#if missing}
				<Badge tone="warning">client library not installed</Badge>
			{:else}
				<Badge tone="success">{LABELS[settings.backend] ?? settings.backend} active</Badge>
			{/if}
		</div>

		{#if settings.backend === 's3'}
			<div>
				<Label for="storage-bucket">Bucket</Label>
				<Input id="storage-bucket" bind:value={settings.s3.bucket} placeholder="lab-checkpoints" />
			</div>
			<div>
				<Label for="storage-prefix">Key prefix</Label>
				<Input id="storage-prefix" bind:value={settings.s3.prefix} placeholder="artifacts/" />
			</div>
			<div>
				<Label for="storage-endpoint">Endpoint</Label>
				<Input
					id="storage-endpoint"
					bind:value={settings.s3.endpoint}
					placeholder="empty for AWS, else https://…r2.cloudflarestorage.com"
				/>
			</div>
			<div>
				<Label for="storage-region">Region</Label>
				<Input id="storage-region" bind:value={settings.s3.region} placeholder="auto" />
			</div>
			<div>
				<Label for="storage-access">Access key</Label>
				<Input
					id="storage-access"
					bind:value={accessKey}
					placeholder={settings.s3.has_access_key ? 'saved — leave blank to keep' : 'key id'}
				/>
			</div>
			<div>
				<Label for="storage-secret">Secret key</Label>
				<Input
					id="storage-secret"
					type="password"
					bind:value={secretKey}
					placeholder={settings.s3.has_credentials ? 'saved — leave blank to keep' : 'secret'}
				/>
			</div>
			<div>
				<Label for="storage-path-style">Path-style addressing</Label>
				<Select
					id="storage-path-style"
					value={settings.s3.path_style ? 'yes' : 'no'}
					onchange={(e) =>
						(settings.s3.path_style =
							(e.currentTarget as HTMLSelectElement).value === 'yes')}
				>
					<option value="yes">path-style (MinIO, R2)</option>
					<option value="no">virtual-hosted (AWS)</option>
				</Select>
			</div>
			<p class="text-[11px] leading-relaxed text-muted-foreground sm:col-span-2">
				Browsers upload straight to the bucket with a signed PUT, so the bucket needs a CORS rule
				allowing PUT from this monitor's origin. Training clients use the same path.
			</p>
		{:else if settings.backend === 'hf'}
			<div>
				<Label for="storage-repo">Repository</Label>
				<Input id="storage-repo" bind:value={settings.hf.repo_id} placeholder="org/checkpoints" />
			</div>
			<div>
				<Label for="storage-repo-type">Repository type</Label>
				<Select id="storage-repo-type" bind:value={settings.hf.repo_type}>
					<option value="dataset">dataset</option>
					<option value="model">model</option>
					<option value="space">space</option>
				</Select>
			</div>
			<div>
				<Label for="storage-hf-prefix">Path prefix</Label>
				<Input id="storage-hf-prefix" bind:value={settings.hf.prefix} placeholder="artifacts/" />
			</div>
			<div>
				<Label for="storage-hf-token">Access token</Label>
				<Input
					id="storage-hf-token"
					type="password"
					bind:value={token}
					placeholder={settings.hf.has_token ? 'saved — leave blank to keep' : 'hf_…'}
				/>
			</div>
			<p class="text-[11px] leading-relaxed text-muted-foreground sm:col-span-2">
				Hugging Face has no signed upload, so the monitor receives the body and forwards it to
				the repository. Large files still cross the proxy limit in front of the monitor.
			</p>
		{:else}
			<p class="text-[11px] leading-relaxed text-muted-foreground sm:col-span-2">
				Content-addressed files under <span class="font-mono">var/blobs</span>. Backing up
				the data directory keeps the registry and its bytes together.
			</p>
		{/if}
	</div>

	<div class="mt-3 flex flex-wrap items-center justify-between gap-2">
		<span class="text-[11px] text-muted-foreground">
			Available here: {settings.available.map((item) => LABELS[item] ?? item).join(', ')}
		</span>
		<div class="flex gap-2">
			<Button variant="outline" onclick={test} disabled={testing || missing}>
				<HardDrive size={13} /> {testing ? 'Testing…' : 'Test storage'}
			</Button>
			<Button onclick={save} disabled={busy}>
				<Upload size={13} /> {busy ? 'Saving…' : 'Save storage'}
			</Button>
		</div>
	</div>
	{#if error}<p class="mt-2 text-xs text-destructive">{error}</p>{/if}
	{#if notice}<p class="mt-2 text-xs text-success">{notice}</p>{/if}
</Card>
