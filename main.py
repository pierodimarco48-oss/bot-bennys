import asyncio
import datetime
import json
import os
import threading
from typing import Optional

import discord
from discord import app_commands
from discord.ext import tasks
from flask import Flask

# ==========================================
# CONFIGURAZIONE OFFICINA ENVEART
# ==========================================
TOKEN = os.getenv("DISCORD_TOKEN")
GUILD_ID = 1581108380741931079
REPORT_CHANNEL_ID = 1581361555881332871

INVOICE_AUTO_DELETE_SECONDS = 120  # 0 = disattivata
INVOICE_EPHEMERAL = False          # True = anche la fattura è visibile solo a chi la crea
DATA_FILE = "fatture_enveart.json"

ROLE_COMMISSIONI = {
    1581108380813238331: ("Dipendente", 0.10),
    1581108380821618739: ("Meccanico", 0.15),
    1581108380842336459: ("Vice Direttore", 0.20),
}

OFFICINA_MENU = {
    "Kit Extra": {"type": "fixed", "value": 7500.0},
    "Kit Performance": {"type": "percent", "value": 0.30},
    "Kit Sospensioni": {"type": "fixed", "value": 7500.0},
    "Estetica Generale": {"type": "fixed", "value": 5000.0},
    "Swap": {"type": "fixed", "value": 700000.0},
    "Revisione": {"type": "fixed", "value": 62000.0},
}

# ==========================================
# KEEP-ALIVE SERVER (FLASK / RENDER)
# ==========================================
app = Flask(__name__)


@app.route("/")
@app.route("/health")
def home():
    return "Bot Officina EnveArt attivo!", 200


def run_flask():
    port = int(os.getenv("PORT", "8080"))
    app.run(host="0.0.0.0", port=port, debug=False, use_reloader=False)


# ==========================================
# PERSISTENZA DATI
# ==========================================
_data_lock = threading.Lock()


def load_invoices() -> list:
    with _data_lock:
        if not os.path.exists(DATA_FILE):
            return []
        try:
            with open(DATA_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                return data if isinstance(data, list) else []
        except Exception as e:
            print(f"Errore lettura {DATA_FILE}: {e}")
            return []


def save_invoice(record: dict) -> None:
    with _data_lock:
        data = []
        if os.path.exists(DATA_FILE):
            try:
                with open(DATA_FILE, "r", encoding="utf-8") as f:
                    loaded = json.load(f)
                    if isinstance(loaded, list):
                        data = loaded
            except Exception:
                data = []
        data.append(record)
        with open(DATA_FILE, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)


def clear_invoices() -> None:
    with _data_lock:
        with open(DATA_FILE, "w", encoding="utf-8") as f:
            json.dump([], f, ensure_ascii=False, indent=2)


# ==========================================
# HELPER RUOLI & COMMISSIONI
# ==========================================
def get_member_commission(member: discord.abc.User) -> tuple[str, float]:
    if not isinstance(member, discord.Member):
        return ("Dipendente", 0.10)

    best_role_name = "Dipendente"
    best_rate = 0.0
    for role in member.roles:
        if role.id in ROLE_COMMISSIONI:
            role_name, rate = ROLE_COMMISSIONI[role.id]
            if rate > best_rate:
                best_rate = rate
                best_role_name = role_name

    if best_rate == 0.0:
        return ("Nessun ruolo commissione", 0.0)
    return (best_role_name, best_rate)


# ==========================================
# COMPONENTI DISCORD UI
# ==========================================
class FatturaModal(discord.ui.Modal):
    def __init__(self, item_name: str, config: dict):
        super().__init__(title=f"Fattura: {item_name[:35]}")
        self.item_name = item_name
        self.config = config

        self.quantita = discord.ui.TextInput(
            label="Quantità",
            placeholder="Es. 1, 2, 5...",
            default="1",
            required=True,
            max_length=10,
        )
        self.cliente = discord.ui.TextInput(
            label="Nome Cliente",
            placeholder="Es. Marco Rossi",
            required=True,
            max_length=80,
        )
        self.importo_base = discord.ui.TextInput(
            label="Importo base (solo per % o override)",
            placeholder="Es. 100000 (lascia vuoto per listino fisso)",
            required=False,
            max_length=15,
        )

        self.add_item(self.quantita)
        self.add_item(self.cliente)
        if config["type"] == "percent":
            self.importo_base.required = True
        self.add_item(self.importo_base)

    async def on_submit(self, interaction: discord.Interaction):
        try:
            qty = int(self.quantita.value.strip().replace(",", "."))
            if qty <= 0:
                raise ValueError
        except ValueError:
            await interaction.response.send_message(
                "❌ Inserisci una **quantità** valida maggiore di 0.",
                ephemeral=True,
            )
            return

        cliente_nome = self.cliente.value.strip()
        raw_base = self.importo_base.value.strip().replace(",", ".")

        if self.config["type"] == "percent":
            try:
                base_amount = float(raw_base)
                if base_amount <= 0:
                    raise ValueError
            except ValueError:
                await interaction.response.send_message(
                    "❌ Per **Kit Performance** devi inserire un **importo base** valido maggiore di 0.",
                    ephemeral=True,
                )
                return
            unit_price = base_amount * self.config["value"]
            total_amount = unit_price * qty
            pricing_desc = f"{int(self.config['value'] * 100)}% di ${base_amount:,.2f}"
        else:
            if raw_base:
                try:
                    unit_price = float(raw_base)
                    if unit_price <= 0:
                        raise ValueError
                except ValueError:
                    await interaction.response.send_message(
                        "❌ L'importo base inserito non è valido.",
                        ephemeral=True,
                    )
                    return
                pricing_desc = f"Override ${unit_price:,.2f} cad."
            else:
                unit_price = float(self.config["value"])
                pricing_desc = f"Listino ${unit_price:,.2f} cad."
            total_amount = unit_price * qty

        role_name, commission_rate = get_member_commission(interaction.user)
        commission_amount = total_amount * commission_rate

        now_iso = datetime.datetime.now(datetime.timezone.utc).isoformat()
        record = {
            "timestamp": now_iso,
            "operator_id": interaction.user.id,
            "operator_name": interaction.user.display_name,
            "role_name": role_name,
            "commission_rate": commission_rate,
            "item": self.item_name,
            "quantity": qty,
            "client": cliente_nome,
            "total": total_amount,
            "commission": commission_amount,
        }
        save_invoice(record)

        embed = discord.Embed(
            title="🧾 Fattura Registrata — Officina EnveArt",
            color=0x2ECC71,
            timestamp=datetime.datetime.now(datetime.timezone.utc),
        )
        embed.add_field(name="Cliente", value=cliente_nome, inline=True)
        embed.add_field(name="Intervento / Ricambio", value=self.item_name, inline=True)
        embed.add_field(name="Quantità", value=str(qty), inline=True)
        embed.add_field(name="Calcolo", value=pricing_desc, inline=True)
        embed.add_field(name="Totale Fattura", value=f"**${total_amount:,.2f}**", inline=True)
        embed.add_field(
            name="Operatore",
            value=f"{interaction.user.mention} ({role_name} - {int(commission_rate*100)}%)",
            inline=False,
        )
        embed.add_field(
            name="Commissione Maturata",
            value=f"**${commission_amount:,.2f}**",
            inline=True,
        )
        if INVOICE_AUTO_DELETE_SECONDS > 0 and not INVOICE_EPHEMERAL:
            embed.set_footer(
                text=f"Auto-eliminazione tra {INVOICE_AUTO_DELETE_SECONDS}s"
            )

        delete_after: Optional[float] = (
            float(INVOICE_AUTO_DELETE_SECONDS)
            if (INVOICE_AUTO_DELETE_SECONDS > 0 and not INVOICE_EPHEMERAL)
            else None
        )
        await interaction.response.send_message(
            embed=embed,
            ephemeral=INVOICE_EPHEMERAL,
            delete_after=delete_after,
        )


class OfficinaSelect(discord.ui.Select):
    def __init__(self):
        options = []
        for item, cfg in OFFICINA_MENU.items():
            if cfg["type"] == "percent":
                desc = f"Percentuale: {int(cfg['value'] * 100)}% sull'importo base"
            else:
                desc = f"Prezzo fisso: ${cfg['value']:,.2f}"
            options.append(
                discord.SelectOption(
                    label=item,
                    description=desc[:100],
                    value=item,
                )
            )

        super().__init__(
            placeholder="Seleziona una voce del listino...",
            min_values=1,
            max_values=1,
            options=options,
        )

    async def callback(self, interaction: discord.Interaction):
        selected_item = self.values[0]
        cfg = OFFICINA_MENU[selected_item]
        await interaction.response.send_modal(
            FatturaModal(item_name=selected_item, config=cfg)
        )


class OfficinaView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)
        self.add_item(OfficinaSelect())


# ==========================================
# BOT CLIENT
# ==========================================
intents = discord.Intents.default()
intents.members = True
intents.message_content = True


class OfficinaBot(discord.Client):
    def __init__(self):
        super().__init__(intents=intents)
        self.tree = app_commands.CommandTree(self)

    async def setup_hook(self):
        guild = discord.Object(id=GUILD_ID)
        self.tree.copy_global_to(guild=guild)
        synced = await self.tree.sync(guild=guild)
        print(f"Comandi sincronizzati sul server {GUILD_ID}: {len(synced)}")


bot = OfficinaBot()


def build_weekly_report_embed(invoices: list) -> discord.Embed:
    total_revenue = sum(r.get("total", 0.0) for r in invoices)
    total_commissions = sum(r.get("commission", 0.0) for r in invoices)
    total_count = len(invoices)

    by_operator = {}
    for r in invoices:
        op_id = r.get("operator_id")
        if op_id not in by_operator:
            by_operator[op_id] = {
                "name": r.get("operator_name", "Sconosciuto"),
                "role": r.get("role_name", "Dipendente"),
                "count": 0,
                "revenue": 0.0,
                "commission": 0.0,
            }
        by_operator[op_id]["count"] += 1
        by_operator[op_id]["revenue"] += r.get("total", 0.0)
        by_operator[op_id]["commission"] += r.get("commission", 0.0)

    embed = discord.Embed(
        title="📊 REPORT SETTIMANALE — OFFICINA ENVEART",
        color=0x3498DB,
        timestamp=datetime.datetime.now(datetime.timezone.utc),
    )
    embed.add_field(name="Fatture Emesse", value=str(total_count), inline=True)
    embed.add_field(name="Fatturato Totale", value=f"**${total_revenue:,.2f}**", inline=True)
    embed.add_field(name="Stipendi / Commissioni", value=f"**${total_commissions:,.2f}**", inline=True)

    if by_operator:
        lines = []
        for data in sorted(by_operator.values(), key=lambda x: x["revenue"], reverse=True):
            lines.append(
                f"• **{data['name']}** ({data['role']}): "
                f"{data['count']} fatture | Incasso `${data['revenue']:,.2f}` | "
                f"Stipendio **`${data['commission']:,.2f}`**"
            )
        embed.add_field(
            name="Dettaglio Dipendenti",
            value="\n".join(lines)[:1024],
            inline=False,
        )
    else:
        embed.add_field(
            name="Dettaglio Dipendenti",
            value="Nessuna fattura registrata nel periodo.",
            inline=False,
        )

    return embed


@bot.tree.command(
    name="listino",
    description="Apre il pannello listino dell'officina con calcolo quantità",
)
async def listino(interaction: discord.Interaction):
    desc_listino = (
        "Seleziona una voce dal menu qui sotto per inserire **Quantità** e **Nome Cliente**.\n\n"
        "**Listino Ufficiale:**\n"
    )
    for item, cfg in OFFICINA_MENU.items():
        if cfg["type"] == "percent":
            desc_listino += f"• **{item}:** `{int(cfg['value'] * 100)}%`\n"
        else:
            desc_listino += f"• **{item}:** `${cfg['value']:,.2f}`\n"

    embed = discord.Embed(
        title="🛠️ LISTINO INTERVENTI & RICAMBI — OFFICINA ENVEART",
        description=desc_listino,
        color=0xE67E22,
    )
    embed.set_footer(text="Visibile solo a te • Report automatico ogni Venerdì.")
    await interaction.response.send_message(
        embed=embed,
        view=OfficinaView(),
        ephemeral=True,
    )


@bot.tree.command(
    name="report_settimanale",
    description="Genera subito il report settimanale fatture e stipendi",
)
@app_commands.describe(reset="Svuota lo storico dopo aver generato il report")
async def report_settimanale(interaction: discord.Interaction, reset: bool = False):
    invoices = load_invoices()
    embed = build_weekly_report_embed(invoices)
    if reset:
        clear_invoices()
        embed.set_footer(text="Storico azzerato dopo il report.")

    await interaction.response.send_message(embed=embed, ephemeral=True)


@tasks.loop(time=datetime.time(hour=20, minute=0, tzinfo=datetime.timezone.utc))
async def weekly_report_task():
    now = datetime.datetime.now(datetime.timezone.utc)
    if now.weekday() != 4:  # 4 = Venerdì
        return

    channel = bot.get_channel(REPORT_CHANNEL_ID)
    if channel is None:
        try:
            channel = await bot.fetch_channel(REPORT_CHANNEL_ID)
        except Exception as e:
            print(f"Impossibile trovare il canale report {REPORT_CHANNEL_ID}: {e}")
            return

    invoices = load_invoices()
    embed = build_weekly_report_embed(invoices)
    await channel.send(embed=embed)
    clear_invoices()


@weekly_report_task.before_loop
async def before_weekly_report():
    await bot.wait_until_ready()


@bot.event
async def on_ready():
    print(f"Bot Officina connesso come: {bot.user} (ID: {bot.user.id})")
    if not weekly_report_task.is_running():
        weekly_report_task.start()


if __name__ == "__main__":
    if not TOKEN:
        raise RuntimeError("Variabile d'ambiente DISCORD_TOKEN mancante.")

    flask_thread = threading.Thread(target=run_flask, daemon=True)
    flask_thread.start()

    bot.run(TOKEN, reconnect=True)