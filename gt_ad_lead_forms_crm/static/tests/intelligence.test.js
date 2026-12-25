import { expect, test } from "@odoo/hoot";
import { Intelligence } from "@gt_ad_lead_forms_crm/dashboard/intelligence";

function fixture(call) {
    const state = { version: 0, orm: { call } };
    for (const field of ["data", "error", "busy", "filters"]) {
        state[field] = { set(value) { state[field].value = value; } };
    }
    return state;
}

test("a slow older report cannot replace the latest result", async () => {
    let finish;
    const state = fixture((model, method, [filters]) =>
        filters.ad === "1" ? new Promise((resolve) => (finish = resolve)) : Promise.resolve("new")
    );
    const load = Intelligence.prototype.load.bind(state);
    const pending = load({ ad: "1" });
    await load({ ad: "2" });
    finish("old");
    await pending;
    expect(state.data.value).toBe("new");
    expect(state.busy.value).toBe(false);
});

test("changing filters cancels navigation to outdated order details", async () => {
    let opened = false;
    const state = fixture(async () => ({}));
    state.filters = () => ({ ad: "101" });
    state.action = { doAction() { opened = true; } };
    const pending = Intelligence.prototype.open.call(state, "orders");
    state.version++;
    await pending;
    expect(opened).toBe(false);
});

test("a failed refresh clears metrics and can be retried", async () => {
    const state = fixture(async () => { throw new Error("Unavailable"); });
    const load = Intelligence.prototype.load.bind(state);
    state.data.set("previous");
    await load({});
    expect(state.error.value).toBe(true);
    expect(state.data.value).toBe(null);
    state.orm.call = async () => "recovered";
    await load({});
    expect(state.error.value).toBe(false);
    expect(state.data.value).toBe("recovered");
});
