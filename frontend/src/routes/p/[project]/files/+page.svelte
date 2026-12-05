<script lang="ts">
	import { page } from '$app/state';
	import { onDestroy } from 'svelte';
	import { api, apiErrorMessage } from '#lib/api';
	import Badge from '#lib/components/ui/badge.svelte';
	import Button from '#lib/components/ui/button.svelte';
	import Card from '#lib/components/ui/card.svelte';
	import Dialog from '#lib/components/ui/dialog.svelte';
	import Input from '#lib/components/ui/input.svelte';
	import Label from '#lib/components/ui/label.svelte';
	import Select from '#lib/components/ui/select.svelte';
	import { copyText } from '#lib/clipboard';
	import type { GitRepo, Profile, Project, SourceSchema } from '#lib/types';
	import { ago } from '#lib/format';
	import {
		Check,
		ChevronRight,
		Copy,
		Download,
		File as FileIcon,
		FileInput,
		Folder,
		FolderPlus,
		GitBranch,
		HardDrive,
		House,
		Pencil,
		Play,
		RefreshCw,
		Trash2,
		Upload
	} from 'lucide-svelte';

	type Entry = {
		name: string;
		path: string;
		kind: 'dir' | 'file';
		size: number;
		mtime: number;
	};

	type Listing = { path: string; parent: string; entries: Entry[] };
	type ImportResult = {
		files?: number;
		runs?: number;
		points?: number;
		skipped?: number;
	};

	let project = $state<Project | null>(null);
	let path = $state(page.url.searchParams.get('path') ?? '');
	let parent = $state('');
	let entries = $state<Entry[]>([]);
	let filter = $state('');
	let error = $state('');
	let notice = $state('');
	let loading = $state(true);
	let uploading = $state(false);
	let dragging = $state(false);
	let overwrite = $state(false);
	let fileInput = $state<HTMLInputElement | null>(null);
	let folderInput = $state<HTMLInputElement | null>(null);

	let folderOpen = $state(false);
	let folderName = $state('');
	let renameOpen = $state(false);
	let renameEntry = $state<Entry | null>(null);
	let renameName = $state('');
	let sourceOpen = $state(false);
	let sourceEntry = $state<Entry | null>(null);
	let sourceType = $state('event-dir');
	let profiles = $state<Profile[]>([]);
	let sourceSchemas = $state<SourceSchema[]>([]);
	const profile = $derived(profiles.find((item) => item.key === project?.kind));
	const sourceChoices = $derived(
		sourceSchemas.filter((item) => !profile || profile.source_types.includes(item.type))
	);
	let importOpen = $state(false);
	let importEntry = $state<Entry | null>(null);
	let importer = $state('tensorboard');
	let importRun = $state('');
	let importPrefix = $state('');
	let importMsg = $state('');
	let busy = $state(false);

	let gitRepo = $state<GitRepo | null>(null);
	let gitKey = $state('');
	let gitKeyError = $state('');
	let gitError = $state(page.url.searchParams.get('git_error') ?? '');
	let gitBusy = $state(false);
	let gitOpen = $state(false);
	let gitCopied = $state(false);
	let gitTimer: ReturnType<typeof setTimeout> | undefined;
	let gitForm = $state({ url: '', branch: '', directory: '' });
	const gitRunning = $derived(gitRepo?.state === 'syncing');
	const gitTone = $derived(
		gitRepo?.state === 'ready' ? 'success' : gitRepo?.state === 'failed' ? 'danger' : 'warning'
	);

	const crumbs = $derived.by(() => {
		const parts = path.split('/').filter(Boolean);
		return parts.map((name, index) => ({
			name,
			path: parts.slice(0, index + 1).join('/')
		}));
	});

	const visible = $derived.by(() => {
		const query = filter.trim().toLowerCase();
		return query ? entries.filter((entry) => entry.name.toLowerCase().includes(query)) : entries;
	});

	function size(bytes: number): string {
		if (!bytes) return '0 B';
		const units = ['B', 'KiB', 'MiB', 'GiB', 'TiB'];
		let value = bytes;
		let unit = 0;
		while (value >= 1024 && unit < units.length - 1) {
			value /= 1024;
			unit += 1;
		}
		return `${value.toFixed(value >= 10 || unit === 0 ? 0 : 1)} ${units[unit]}`;
	}

	function flash(message: string) {
		notice = message;
		setTimeout(() => {
			if (notice === message) notice = '';
		}, 3500);
	}

	async function load() {
		try {
			const { projects } = await api.get<{ projects: Project[] }>('/api/v1/projects');
			project = projects.find((p) => p.slug === page.params.project || p.id === page.params.project) ?? null;
			if (!project) {
				error = 'Project not found.';
				return;
			}
			const [,, po, so] = await Promise.all([
				loadEntries(),
				loadGit(),
				api.get<{ profiles: Profile[] }>('/api/v1/profiles'),
				api.get<{ sources: SourceSchema[] }>('/api/v1/sources')
			]);
			profiles = po.profiles;
			sourceSchemas = so.sources;
		} catch (err) {
			error = apiErrorMessage(err);
		} finally {
			loading = false;
		}
	}

	async function loadEntries() {
		if (!project) return;
		error = '';
		try {
			const query = new URLSearchParams();
			if (path) query.set('path', path);
			const out = await api.get<Listing>(
				`/api/v1/projects/${project.id}/files${query.size ? `?${query}` : ''}`
			);
			path = out.path;
			parent = out.parent;
			entries = out.entries.filter((entry) => entry.name !== '.git');
		} catch (err) {
			error = apiErrorMessage(err);
			entries = [];
		}
	}

	async function loadGit() {
		if (!project) return;
		clearTimeout(gitTimer);
		try {
			const out = await api.get<{
				repo: GitRepo | null;
				public_key: string;
				key_error: string;
			}>(`/api/v1/projects/${project.id}/git`);
			const was = gitRepo?.state;
			gitRepo = out.repo;
			gitKey = out.public_key;
			gitKeyError = out.key_error;
			if (out.repo?.state === 'syncing') {
				gitTimer = setTimeout(loadGit, 2500);
			} else if (was === 'syncing' && out.repo?.state === 'ready') {
				await loadEntries();
				flash('Repository synced.');
			}
		} catch (err) {
			gitError = apiErrorMessage(err);
		}
	}

	function openGit() {
		gitForm = {
			url: gitRepo?.url ?? '',
			branch: gitRepo?.branch ?? '',
			directory: gitRepo?.directory ?? ''
		};
		gitError = '';
		gitOpen = true;
	}

	async function submitGit() {
		if (!project || !gitForm.url.trim()) return;
		gitBusy = true;
		gitError = '';
		try {
			const out = await api.post<{ repo: GitRepo }>(
				`/api/v1/projects/${project.id}/git/sync`,
				{
					url: gitForm.url.trim(),
					branch: gitForm.branch.trim(),
					directory: gitForm.directory.trim()
				}
			);
			gitRepo = out.repo;
			gitOpen = false;
			flash('Sync started.');
			await loadGit();
		} catch (err) {
			gitError = apiErrorMessage(err);
		} finally {
			gitBusy = false;
		}
	}

	async function syncGit() {
		if (!gitRepo) return;
		gitForm = {
			url: gitRepo.url,
			branch: gitRepo.branch,
			directory: gitRepo.directory
		};
		await submitGit();
	}

	async function copyGitKey() {
		gitCopied = await copyText(gitKey);
		setTimeout(() => (gitCopied = false), 1200);
	}

	async function forgetGit() {
		if (!project || !confirm('Forget this repository? The checked-out files stay in the workspace.')) return;
		gitBusy = true;
		gitError = '';
		try {
			await api.del(`/api/v1/projects/${project.id}/git`);
			gitRepo = null;
			flash('Repository link removed; files were kept.');
		} catch (err) {
			gitError = apiErrorMessage(err);
		} finally {
			gitBusy = false;
		}
	}

	onDestroy(() => clearTimeout(gitTimer));

	async function navigate(next: string) {
		path = next;
		const url = new URL(window.location.href);
		if (next) url.searchParams.set('path', next);
		else url.searchParams.delete('path');
		history.replaceState({}, '', url);
		await loadEntries();
	}

	function pickFiles(event: Event, fromFolder: boolean) {
		const input = event.currentTarget as HTMLInputElement;
		const picked = Array.from(input.files ?? []);
		input.value = '';
		if (picked.length) void uploadFiles(picked, fromFolder);
	}

	async function uploadFiles(picked: File[], fromFolder: boolean) {
		if (!project || !picked.length) return;
		uploading = true;
		error = '';
		try {
			const form = new FormData();
			for (const file of picked) {
				const relative = fromFolder
					? (file as File & { webkitRelativePath?: string }).webkitRelativePath || file.name
					: file.name;
				form.append('files', file);
				form.append('paths', path ? `${path}/${relative}` : relative);
			}
			form.append('overwrite', overwrite ? 'true' : 'false');
			const response = await fetch(`/api/v1/projects/${project.id}/files/upload`, {
				method: 'POST',
				credentials: 'same-origin',
				body: form
			});
			const body = (await response.json().catch(() => null)) as
				| { count?: number; bytes?: number; detail?: string }
				| null;
			if (!response.ok) throw new Error(body?.detail || `${response.status} ${response.statusText}`);
			const count = body?.count ?? picked.length;
			flash(`Uploaded ${count} ${count === 1 ? 'file' : 'files'} (${size(body?.bytes ?? 0)}).`);
			await loadEntries();
		} catch (err) {
			error = apiErrorMessage(err);
		} finally {
			uploading = false;
		}
	}

	function dropFiles(event: DragEvent) {
		event.preventDefault();
		dragging = false;
		const picked = Array.from(event.dataTransfer?.files ?? []);
		if (picked.length) void uploadFiles(picked, false);
	}

	async function createFolder() {
		if (!project || !folderName.trim()) return;
		busy = true;
		error = '';
		try {
			await api.post(`/api/v1/projects/${project.id}/files/folder`, {
				path,
				name: folderName.trim()
			});
			folderOpen = false;
			folderName = '';
			await loadEntries();
		} catch (err) {
			error = apiErrorMessage(err);
		} finally {
			busy = false;
		}
	}

	function openRename(entry: Entry) {
		renameEntry = entry;
		renameName = entry.name;
		renameOpen = true;
	}

	async function submitRename() {
		if (!project || !renameEntry || !renameName.trim()) return;
		busy = true;
		error = '';
		try {
			await api.post(`/api/v1/projects/${project.id}/files/rename`, {
				path: renameEntry.path,
				name: renameName.trim()
			});
			renameOpen = false;
			await loadEntries();
		} catch (err) {
			error = apiErrorMessage(err);
		} finally {
			busy = false;
		}
	}

	async function remove(entry: Entry) {
		if (!project || !confirm(`Delete ${entry.name}? This cannot be undone.`)) return;
		error = '';
		try {
			await api.del(
				`/api/v1/projects/${project.id}/files?path=${encodeURIComponent(entry.path)}`
			);
			await loadEntries();
		} catch (err) {
			error = apiErrorMessage(err);
		}
	}

	function download(entry: Entry) {
		if (!project) return;
		const route = entry.kind === 'dir' ? 'archive' : 'download';
		const link = document.createElement('a');
		link.href = `/api/v1/projects/${project.id}/files/${route}?path=${encodeURIComponent(entry.path)}`;
		link.download = '';
		document.body.appendChild(link);
		link.click();
		link.remove();
	}

	function openSource(entry: Entry) {
		sourceEntry = entry;
		sourceType = project?.config?.source?.type ?? sourceChoices[0]?.type ?? 'event-dir';
		sourceOpen = true;
	}

	async function applySource() {
		if (!project || !sourceEntry) return;
		busy = true;
		error = '';
		try {
			const out = await api.post<{ project: Project }>(
				`/api/v1/projects/${project.id}/files/source`,
				{ path: sourceEntry.path, type: sourceType }
			);
			project = out.project;
			sourceOpen = false;
			flash(`The watcher now reads ${sourceEntry.path || 'the workspace root'}.`);
		} catch (err) {
			error = apiErrorMessage(err);
		} finally {
			busy = false;
		}
	}

	function openImport(entry: Entry) {
		importEntry = entry;
		importer = entry.kind === 'dir' ? 'tensorboard' : 'wandb';
		importRun = entry.name.replace(/\.[^.]+$/, '');
		importPrefix = '';
		importMsg = '';
		importOpen = true;
	}

	async function runImport() {
		if (!project || !importEntry) return;
		busy = true;
		importMsg = '';
		error = '';
		try {
			const out = await api.post<ImportResult>(
				`/api/v1/projects/${project.id}/files/import`,
				{
					path: importEntry.path,
					importer,
					run: importRun.trim(),
					prefix: importPrefix.trim()
				}
			);
			const units =
				importer === 'tensorboard' || importer === 'visualdl'
					? `${out.files ?? 0} log file${(out.files ?? 0) === 1 ? '' : 's'}`
					: `${out.runs ?? 0} run${(out.runs ?? 0) === 1 ? '' : 's'}`;
			importMsg = `${units}, ${out.points ?? 0} points stored, ${out.skipped ?? 0} already present.`;
		} catch (err) {
			importMsg = apiErrorMessage(err);
		} finally {
			busy = false;
		}
	}

	load();
</script>

<svelte:head><title>Files · {project?.name ?? 'Project'}</title></svelte:head>

<div class="mx-auto max-w-6xl px-3 py-4 sm:px-6 sm:py-6">
	<header class="flex flex-wrap items-end justify-between gap-3">
		<div>
			<p class="text-xs text-muted-foreground">{project?.name}</p>
			<h1 class="text-xl font-semibold tracking-tight">Files</h1>
			<p class="mt-1 max-w-2xl text-xs text-muted-foreground">
				One workspace per project, stored beside the database. Upload a TensorBoard logdir, a W&amp;B
				export or a directory of CSVs, then point the watcher or an importer at it.
			</p>
		</div>
		<div class="flex flex-wrap items-center gap-2">
			<label class="flex items-center gap-1.5 text-[11px] text-muted-foreground">
				<input type="checkbox" bind:checked={overwrite} />
				Replace
			</label>
			<Button variant="outline" size="sm" onclick={() => (folderOpen = true)}>
				<FolderPlus size={13} /> New folder
			</Button>
			<Button variant="outline" size="sm" onclick={() => fileInput?.click()} disabled={uploading}>
				<Upload size={13} /> Upload files
			</Button>
			<Button size="sm" onclick={() => folderInput?.click()} disabled={uploading}>
				<Upload size={13} /> Upload folder
			</Button>
		</div>
	</header>

	<input
		bind:this={fileInput}
		type="file"
		multiple
		class="hidden"
		onchange={(event) => pickFiles(event, false)}
	/>
	<input
		bind:this={folderInput}
		type="file"
		multiple
		webkitdirectory
		class="hidden"
		onchange={(event) => pickFiles(event, true)}
	/>

	{#if error}
		<p class="mt-4 rounded-md border border-destructive/30 bg-destructive/10 px-3 py-2 text-xs text-destructive">{error}</p>
	{/if}
	{#if notice}
		<p class="mt-4 rounded-md border border-success/30 bg-success/10 px-3 py-2 text-xs text-success">{notice}</p>
	{/if}

	<Card
		class="mt-4"
		title="Git repository"
		description="Clone code, configs or small files into this workspace. Large checkpoints and datasets belong in the registry."
	>
		{#if gitRepo}
			<div class="flex flex-wrap items-center gap-x-4 gap-y-2 text-xs">
				<Badge tone={gitTone}>{gitRepo.state}</Badge>
				<span class="min-w-0 flex-1 truncate font-mono text-[11px]" title={gitRepo.url}>{gitRepo.url}</span>
				{#if gitRepo.branch}<span class="text-muted-foreground">{gitRepo.branch}</span>{/if}
				{#if gitRepo.directory}<span class="text-muted-foreground">→ {gitRepo.directory}</span>{/if}
				{#if gitRepo.commit}
					<span class="font-mono text-[11px] text-muted-foreground" title={gitRepo.commit}>{gitRepo.commit.slice(0, 12)}</span>
				{/if}
				<span class="text-[10px] text-muted-foreground">{ago(gitRepo.updated_at)}</span>
				<div class="flex gap-1">
					<Button variant="outline" size="sm" onclick={syncGit} disabled={gitBusy || gitRunning}>
						<RefreshCw size={12} /> {gitRunning ? 'Syncing…' : 'Sync now'}
					</Button>
					<Button variant="ghost" size="sm" onclick={openGit} disabled={gitRunning}>Change</Button>
					<Button variant="ghost" size="sm" onclick={forgetGit} disabled={gitBusy || gitRunning}>Forget</Button>
				</div>
			</div>
			{#if gitRepo.error}
				<p class="mt-2 rounded-md border border-destructive/30 bg-destructive/5 px-2 py-1.5 text-[11px] text-destructive">{gitRepo.error}</p>
			{/if}
			{#if gitError}<p class="mt-2 text-[11px] text-destructive">{gitError}</p>{/if}
		{:else}
			<div class="flex flex-wrap items-center justify-between gap-3">
				<p class="max-w-2xl text-xs leading-relaxed text-muted-foreground">
					Connect a repository instead of uploading the same tree by hand. The monitor clones with its own SSH key; add the public key as a read-only deploy key for private repositories. Pulls are fast-forward only and stop if the folder has local changes.
				</p>
				<Button variant="outline" size="sm" onclick={openGit}><GitBranch size={13} /> Connect repository</Button>
			</div>
			{#if gitError}<p class="mt-2 text-[11px] text-destructive">{gitError}</p>{/if}
		{/if}
	</Card>

	<div
		class="mt-4 rounded-lg border border-dashed p-1 transition-colors {dragging
			? 'border-brand bg-brand/5'
			: 'border-transparent'}"
		role="presentation"
		ondragover={(event) => {
			event.preventDefault();
			dragging = true;
		}}
		ondragleave={() => (dragging = false)}
		ondrop={dropFiles}
	>
		<Card padded={false}>
			<div class="flex flex-wrap items-center gap-2 border-b border-border px-3 py-2">
				<button
					type="button"
					class="inline-flex items-center gap-1.5 rounded-md px-2 py-1 text-xs text-muted-foreground hover:bg-muted hover:text-foreground"
					onclick={() => navigate('')}
				>
					<House size={13} /> Workspace
				</button>
				{#each crumbs as crumb (crumb.path)}
					<ChevronRight size={12} class="text-muted-foreground" />
					<button
						type="button"
						class="max-w-40 truncate rounded-md px-2 py-1 text-xs hover:bg-muted"
						onclick={() => navigate(crumb.path)}
					>
						{crumb.name}
					</button>
				{/each}
				<div class="ms-auto flex items-center gap-2">
					<Input
						class="h-7 w-36 text-[11px]"
						placeholder="Filter files"
						bind:value={filter}
					/>
					<Button variant="ghost" size="icon" title="Refresh" onclick={loadEntries}>
						<RefreshCw size={13} />
					</Button>
				</div>
			</div>

			{#if loading}
				<p class="px-4 py-10 text-center text-xs text-muted-foreground">Loading…</p>
			{:else if !entries.length}
				<div class="grid place-items-center gap-2 px-4 py-14 text-center">
					<HardDrive size={24} class="text-muted-foreground" />
					<p class="text-sm font-medium">This folder is empty.</p>
					<p class="max-w-md text-xs text-muted-foreground">
						Upload files or a whole folder, or connect a Git repository above. Dropping files here puts them in {path || 'the workspace root'}.
					</p>
				</div>
			{:else}
				<div class="overflow-x-auto">
					<table class="w-full text-left text-xs">
						<thead class="border-b border-border text-[11px] text-muted-foreground">
							<tr>
								<th class="px-4 py-2 font-medium">Name</th>
								<th class="w-24 px-3 py-2 font-medium">Size</th>
								<th class="w-28 px-3 py-2 font-medium">Modified</th>
								<th class="w-52 px-3 py-2 font-medium"></th>
							</tr>
						</thead>
						<tbody>
							{#each visible as entry (entry.path)}
								<tr class="border-b border-border/40 last:border-0 hover:bg-muted/30">
									<td class="px-4 py-2">
										{#if entry.kind === 'dir'}
											<button
												type="button"
												class="inline-flex max-w-full items-center gap-2 font-medium hover:text-brand"
												onclick={() => navigate(entry.path)}
											>
												<Folder size={14} class="shrink-0 text-brand/80" />
												<span class="truncate">{entry.name}</span>
											</button>
										{:else}
											<span class="inline-flex max-w-full items-center gap-2">
												<FileIcon size={14} class="shrink-0 text-muted-foreground" />
												<span class="truncate">{entry.name}</span>
											</span>
										{/if}
									</td>
									<td class="px-3 py-2 tabular-nums text-muted-foreground">
										{entry.kind === 'dir' ? '—' : size(entry.size)}
									</td>
									<td class="px-3 py-2 text-muted-foreground">{ago(entry.mtime)}</td>
									<td class="px-3 py-2">
										<div class="flex items-center justify-end gap-1">
											{#if entry.kind === 'dir'}
												<Button
													variant="ghost"
													size="icon"
													title="Use as watched directory"
													onclick={() => openSource(entry)}
												>
													<Play size={13} />
												</Button>
											{/if}
											<Button
												variant="ghost"
												size="icon"
												title="Import from this path"
												onclick={() => openImport(entry)}
											>
												<FileInput size={13} />
											</Button>
											<Button
												variant="ghost"
												size="icon"
												title={entry.kind === 'dir' ? 'Download as zip' : 'Download'}
												onclick={() => download(entry)}
											>
												<Download size={13} />
											</Button>
											<Button variant="ghost" size="icon" title="Rename" onclick={() => openRename(entry)}>
												<Pencil size={13} />
											</Button>
											<Button variant="ghost" size="icon" title="Delete" onclick={() => remove(entry)}>
												<Trash2 size={13} />
											</Button>
										</div>
									</td>
								</tr>
							{:else}
								<tr>
									<td colspan="4" class="px-4 py-8 text-center text-muted-foreground">
										No names match “{filter}”.
									</td>
								</tr>
							{/each}
						</tbody>
					</table>
				</div>
			{/if}

			<div class="flex flex-wrap items-center gap-2 border-t border-border/60 px-4 py-2 text-[11px] text-muted-foreground">
				<Badge tone="info">
					{entries.length} {entries.length === 1 ? 'entry' : 'entries'}
				</Badge>
				{#if uploading}
					<span class="inline-flex items-center gap-1.5"><Upload size={12} /> Uploading…</span>
				{/if}
				{#if parent !== path}
					<button
						type="button"
						class="ms-auto rounded-md px-2 py-0.5 hover:bg-muted hover:text-foreground"
						onclick={() => navigate(parent)}
					>
						Up one level
					</button>
				{/if}
			</div>
		</Card>
	</div>
</div>

<Dialog
	bind:open={gitOpen}
	title="Git repository"
	description="Clone a repository into this workspace. The checkout is shallow and read-only in spirit: pulls stop when the folder has local changes."
	wide
>
	<div class="space-y-3">
		<div>
			<Label for="giturl">Repository URL</Label>
			<Input id="giturl" bind:value={gitForm.url} placeholder="git@github.com:lab/trainer.git" />
			<p class="mt-1.5 text-[11px] text-muted-foreground">
				Use <code>https://</code> for a public repository, or an <code>ssh://</code> / <code>git@host:path</code> URL with the key below.
			</p>
		</div>
		<div class="grid gap-2 sm:grid-cols-2">
			<div>
				<Label for="gitbranch">Branch (optional)</Label>
				<Input id="gitbranch" bind:value={gitForm.branch} placeholder="main" />
			</div>
			<div>
				<Label for="gitdir">Folder (optional)</Label>
				<Input id="gitdir" bind:value={gitForm.directory} placeholder="trainer" />
			</div>
		</div>
		<div class="rounded-md border border-border bg-muted/30 p-3">
			<p class="text-[11px] font-medium">Private repository?</p>
			<p class="mt-1 text-[11px] leading-relaxed text-muted-foreground">
				Add this public key as a read-only deploy key on the repository, then sync. The monitor keeps the private half beside its database.
			</p>
			{#if gitKey}
				<div class="mt-2 flex items-start gap-2">
					<pre class="min-w-0 flex-1 overflow-x-auto whitespace-pre-wrap break-all rounded border border-border bg-background p-2 font-mono text-[10px]">{gitKey}</pre>
					<Button variant="outline" size="sm" onclick={copyGitKey}>
						{#if gitCopied}<Check size={12} /> Copied{:else}<Copy size={12} /> Copy{/if}
					</Button>
				</div>
			{:else if gitKeyError}
				<p class="mt-2 text-[11px] text-destructive">{gitKeyError}</p>
			{/if}
		</div>
		{#if gitError}<p class="text-xs text-destructive">{gitError}</p>{/if}
	</div>
	<footer class="mt-4 flex justify-end gap-2">
		<Button variant="ghost" onclick={() => (gitOpen = false)}>Cancel</Button>
		<Button onclick={submitGit} disabled={gitBusy || !gitForm.url.trim()}>
			{gitBusy ? 'Starting…' : gitRepo ? 'Sync now' : 'Clone repository'}
		</Button>
	</footer>
</Dialog>

<Dialog bind:open={folderOpen} title="New folder" description="It is created inside {path || 'the workspace root'}.">
	<div>
		<Label for="foldername">Name</Label>
		<Input id="foldername" bind:value={folderName} placeholder="tb" />
	</div>
	<footer class="mt-4 flex justify-end gap-2">
		<Button variant="ghost" onclick={() => (folderOpen = false)}>Cancel</Button>
		<Button onclick={createFolder} disabled={busy || !folderName.trim()}>Create</Button>
	</footer>
</Dialog>

<Dialog bind:open={renameOpen} title="Rename" description={renameEntry?.path}>
	<div>
		<Label for="renamefile">Name</Label>
		<Input id="renamefile" bind:value={renameName} />
	</div>
	<footer class="mt-4 flex justify-end gap-2">
		<Button variant="ghost" onclick={() => (renameOpen = false)}>Cancel</Button>
		<Button onclick={submitRename} disabled={busy || !renameName.trim()}>Rename</Button>
	</footer>
</Dialog>

<Dialog
	bind:open={sourceOpen}
	title="Watch this folder"
	description="The project watcher scans it every 15 seconds. Existing metrics are not removed."
>
	<p class="rounded-md border border-border bg-background px-3 py-2 font-mono text-[11px]">
		{sourceEntry?.path || '/'}
	</p>
	<div class="mt-3">
		<Label for="sourcetype">Layout</Label>
		<Select id="sourcetype" bind:value={sourceType}>
			{#each sourceChoices as item (item.type)}
				<option value={item.type}>{item.label}</option>
			{/each}
		</Select>
	</div>
	<footer class="mt-4 flex justify-end gap-2">
		<Button variant="ghost" onclick={() => (sourceOpen = false)}>Cancel</Button>
		<Button onclick={applySource} disabled={busy}>Use this folder</Button>
	</footer>
</Dialog>

<Dialog
	bind:open={importOpen}
	title="Import from {importEntry?.name}"
	description="Points already present are skipped, so running an import twice is safe."
>
	<p class="rounded-md border border-border bg-background px-3 py-2 font-mono text-[11px]">
		{importEntry?.path}
	</p>
	<div class="mt-3 grid gap-2 sm:grid-cols-2">
		<div>
			<Label for="importer">Format</Label>
			<Select id="importer" bind:value={importer}>
				<option value="tensorboard">TensorBoard events</option>
				<option value="visualdl">VisualDL logs</option>
				<option value="wandb">Weights &amp; Biases</option>
				<option value="mlflow">MLflow</option>
				<option value="swanlab">SwanLab</option>
			</Select>
		</div>
		{#if importer === 'tensorboard' || importer === 'visualdl'}
			<div>
				<Label for="importrun">Run key</Label>
				<Input id="importrun" bind:value={importRun} placeholder={profile?.placeholders?.import_run ?? 'run-1'} />
			</div>
		{:else}
			<div>
				<Label for="importprefix">Run key prefix (optional)</Label>
				<Input id="importprefix" bind:value={importPrefix} placeholder="w-" />
			</div>
		{/if}
	</div>
	{#if importMsg}
		<p class="mt-3 whitespace-pre-wrap text-[11px] text-muted-foreground">{importMsg}</p>
	{/if}
	<footer class="mt-4 flex justify-end gap-2">
		<Button variant="ghost" onclick={() => (importOpen = false)}>Close</Button>
		<Button onclick={runImport} disabled={busy || ((importer === 'tensorboard' || importer === 'visualdl') && !importRun.trim())}>
			Import
		</Button>
	</footer>
</Dialog>
