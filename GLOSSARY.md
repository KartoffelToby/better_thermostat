# Better Thermostat

The language of the Better Thermostat project towards its users: how it names the devices it controls and what it says about them. Names used inside the code are kept in `glossary.toml`.

## Device list

**Device entry**:
One radiator thermostat model together with the Home Assistant integration it is connected through. The same model under two integrations is two device entries, because each integration exposes different controls.
_Avoid_: Supported device, product, model (when the integration matters)

**Device test**:
Seven days of normal operation of one **device entry** with Better Thermostat, judged from its diagnostics download against fixed limits.
_Avoid_: Certification, field test, trial

**Works with Better Thermostat**:
The status of a **device entry** that has passed a **device test**. It names the firmware it was tested with and stays valid for newer firmware until it is withdrawn.
_Avoid_: Certified, supported, compatible

**Withdrawal**:
The decision that a **device entry** no longer **works with Better Thermostat**, taken when a diagnostics download shows the fault. The entry stays in the list with the date, the firmware and the reason.
_Avoid_: Expiry, removal, downgrade

**Built-in support**:
The status of a **device entry** whose model has dedicated handling in Better Thermostat but no passed **device test**.
_Avoid_: Known to work, supported

**Badge**:
The picture, based on the project's logo, that shows a **device entry** **works with Better Thermostat**. Only the project itself uses it.
_Avoid_: Seal, certificate, label

**Proven sensor**:
A room temperature sensor the project recommends. It has not been through a **device test**, so it has no status and no **badge**.
_Avoid_: Tested sensor, certified sensor

**Paid link**:
A link to a shop that earns the project a commission and is marked as advertising right beside it. Beside a **proven sensor**, only a **device entry** that **works with Better Thermostat** carries one on the page with the device list.
_Avoid_: Amazon link, affiliate link
