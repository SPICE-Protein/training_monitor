<script lang="ts">
	// Mol* is a few megabytes, so it is imported only when a molecule panel
	// is actually on screen. Same for its stylesheet.
	let { url, format = 'pdb', height = 260 }: {
		url: string | null;
		format?: 'pdb' | 'mmcif';
		height?: number;
	} = $props();

	let el: HTMLDivElement;
	let error = $state('');

	$effect(() => {
		const src = url;
		const fmt = format;
		if (!el || !src) return;
		let live = true;
		let viewer: { dispose(): void } | null = null;
		error = '';

		(async () => {
			try {
				await import('molstar/build/viewer/theme/dark.css');
				const { Viewer } = await import('molstar/lib/apps/viewer/app');
				if (!live) return;
				const v = await Viewer.create(el, {
					layoutIsExpanded: false,
					layoutShowControls: false,
					layoutShowSequence: false,
					layoutShowLog: false,
					layoutShowLeftPanel: false,
					collapseLeftPanel: true,
					collapseRightPanel: true,
					viewportShowReset: false,
					viewportShowExpand: false,
					viewportShowControls: false,
					viewportShowSettings: false,
					viewportShowSelectionMode: false,
					viewportShowAnimation: false,
					viewportShowTrajectoryControls: false,
					viewportShowScreenshotControls: false,
					viewportShowToggleFullscreen: false,
					viewportBackgroundColor: 'rgb(23,23,23)'
				});
				viewer = v;
				if (!live) {
					v.dispose();
					return;
				}
				await v.loadStructureFromUrl(src, fmt);
			} catch (e) {
				if (live) error = e instanceof Error ? e.message : String(e);
			}
		})();

		return () => {
			live = false;
			viewer?.dispose();
			viewer = null;
		};
	});
</script>

<div class="relative overflow-hidden rounded" style="height: {height}px">
	<div bind:this={el} class="h-full w-full"></div>
	{#if error}
		<p class="absolute inset-0 grid place-items-center bg-background/80 p-3 text-center text-xs text-destructive">
			Cannot render this structure: {error}
		</p>
	{/if}
</div>