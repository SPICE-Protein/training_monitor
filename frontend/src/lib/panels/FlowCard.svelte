<script lang="ts">
	import { Handle, Position, type NodeProps } from '@xyflow/svelte';

	let { data, selected }: NodeProps = $props();

	const kind = $derived((data as any).kind ?? 'action');
	const ports = $derived(
		kind === 'condition' ? ['true', 'false'] : kind === 'note' ? [] : ['out']
	);
	const accent: Record<string, string> = {
		trigger: 'border-brand/60 text-brand',
		condition: 'border-border text-muted-foreground',
		lua: 'border-purple-400/50 text-purple-300',
		action: 'border-border text-foreground',
		merge: 'border-border text-muted-foreground',
		note: 'border-warning/40 text-warning',
		run: 'border-brand/60 text-brand',
		session: 'border-sky-400/50 text-sky-300',
		eval: 'border-purple-400/50 text-purple-300',
		state: 'border-emerald-400/50 text-emerald-300',
		harvest: 'border-emerald-400/50 text-emerald-300'
	};
	const runState = $derived((data as any).runState as string | undefined);
	const dot: Record<string, string> = {
		succeeded: 'bg-success',
		failed: 'bg-destructive',
		running: 'bg-brand',
		skipped: 'bg-muted-foreground/40',
		canceled: 'bg-warning'
	};
	const subtitle = $derived(
		kind === 'trigger'
			? (data as any).event
			: kind === 'condition'
				? (data as any).expr
				: kind === 'action'
					? (data as any).action
					: kind === 'lua'
						? 'main(ctx)'
						: kind === 'note'
							? 'comment'
							: kind === 'run' || kind === 'eval'
								? (data as any).run_key
								: kind === 'session'
									? ((data as any).targets ?? (data as any).queue)
									: kind === 'state' || kind === 'harvest'
										? (data as any).path
										: ''
	);
</script>

<div
	class="w-52 rounded-lg border bg-card px-3 py-2 shadow-lg {accent[kind] ?? accent.action} {selected
		? 'ring-2 ring-brand/60'
		: ''}"
>
	{#if kind !== 'trigger'}
		<Handle type="target" position={Position.Left} class="!h-2.5 !w-2.5 !bg-background !border-2 !border-input" />
	{/if}

	<div class="flex items-center justify-between gap-2">
		<span class="text-[10px] font-semibold uppercase tracking-wide opacity-80">{kind}</span>
		{#if runState}
			<span class="h-1.5 w-1.5 rounded-full {dot[runState] ?? 'bg-muted-foreground/40'}" title={runState}></span>
		{:else if kind === 'trigger'}
			<span class="rounded bg-brand/15 px-1.5 py-0.5 text-[9px] font-medium text-brand">start</span>
		{/if}
	</div>
	<p class="mt-0.5 truncate text-xs font-medium text-foreground">{data.label ?? kind}</p>
	{#if subtitle}
		<p class="mt-0.5 truncate font-mono text-[10px] text-muted-foreground">{subtitle}</p>
	{/if}

	{#each ports as port, i (port)}
		<Handle
			type="source"
			position={Position.Right}
			id={port}
			class="!h-2.5 !w-2.5 !bg-background !border-2 !border-input"
			style="top: {ports.length === 1 ? 50 : 34 + i * 32}%"
		/>
		{#if ports.length > 1}
			<span
				class="absolute -right-8 -translate-y-1/2 rounded bg-card px-1 text-[9px] text-muted-foreground"
				style="top: {ports.length === 1 ? 50 : 34 + i * 32}%"
			>{port}</span>
		{/if}
	{/each}
</div>