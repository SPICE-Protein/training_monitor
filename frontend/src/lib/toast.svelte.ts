export type ToastTone = 'info' | 'success' | 'warning' | 'error';

export type ToastItem = {
	id: number;
	message: string;
	tone: ToastTone;
};

let seq = 1;

class ToastStore {
	items = $state<ToastItem[]>([]);

	push(message: string, tone: ToastTone = 'info', duration = 2600) {
		const id = seq++;
		this.items = [...this.items, { id, message, tone }];
		if (duration > 0) {
			setTimeout(() => this.dismiss(id), duration);
		}
		return id;
	}

	success(message: string, duration = 2400) {
		return this.push(message, 'success', duration);
	}

	error(message: string, duration = 4000) {
		return this.push(message, 'error', duration);
	}

	warning(message: string, duration = 3200) {
		return this.push(message, 'warning', duration);
	}

	info(message: string, duration = 2400) {
		return this.push(message, 'info', duration);
	}

	dismiss(id: number) {
		this.items = this.items.filter((item) => item.id !== id);
	}
}

export const toast = new ToastStore();
