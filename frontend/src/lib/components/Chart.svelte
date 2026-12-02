<script lang="ts">
	import { onMount } from 'svelte';

	let { option, height = 260 }: { option: any; height?: number } = $props();

	let el: HTMLDivElement;
	let chart: any = null;
	let disposed = false;
	let gl: Promise<unknown> | null = null;

	// echarts is ~1.7 MB and echarts-gl is ~5 MB, so neither belongs in the
	// chunk a route has to download before it can render. Both arrive after
	// mount, and the 3D renderer only when the option actually asks for it.
	function needsGl(opt: any): boolean {
		try {
			const text = JSON.stringify(opt);
			return (
				text.includes('"grid3D"') ||
				text.includes('"scatter3D"') ||
				text.includes('"geo3D"') ||
				text.includes('"globe"')
			);
		} catch {
			return false;
		}
	}

	async function ensureGl(opt: any) {
		if (!needsGl(opt)) return;
		if (!gl) gl = import('echarts-gl');
		await gl;
	}

	$effect(() => {
		const opt = option;
		if (!el || !chart) return;
		ensureGl(opt).then(() => {
			if (!disposed && chart) chart.setOption(opt, true);
		});
	});

	onMount(() => {
		disposed = false;
		let observer: ResizeObserver | null = null;
		(async () => {
			const echarts = await import('echarts');
			await ensureGl(option);
			if (disposed || !el) return;
			chart = echarts.init(el, null, { renderer: 'canvas' });
			chart.setOption(option, true);
			observer = new ResizeObserver(() => chart?.resize());
			observer.observe(el);
		})();
		return () => {
			disposed = true;
			observer?.disconnect();
			chart?.dispose();
			chart = null;
		};
	});
</script>

<div bind:this={el} style="height: {height}px; width: 100%"></div>