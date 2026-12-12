import os
from datetime import datetime, timezone
from flask import Flask
from threading import Thread
import discord
from discord.ext import commands, tasks

# --- CONFIGURAZIONE FLASK PER UPTIMEROBOT (24/7) ---
app = Flask('')

@app.route('/')
def home():
    return "Officina EnveArt Bot is running!"

def run():
    app.run(host='0.0.0.0', port=8080, threaded=True)

def keep_alive():
    t = Thread(target=run)
    t.daemon = True
    t.start()

# --- CONFIGURAZIONE BOT DISCORD ---
intents = discord.Intents.default()
intents.message_content = True
intents.members = True

bot = commands.Bot(command_prefix='!', intents=intents)

# --- ID SERVER E CANALI ---
GUILD_ID = 1581108380741931079
REPORT_CHANNEL_ID = 1581361555881332871

# --- RUOLI E PERCENTUALI MECCANICI ---
ROLES_CONFIG = {
    1581108380813238331: {"name": "Dipendente", "percent": 0.10},
    1581108380821618739: {"name": "Meccanico", "percent": 0.15},
    1581108380842336459: {"name": "Vice Direttore", "percent": 0.20},
}

# --- LISTINO PREZZI OFFICINA ---
OFFICINA_MENU = {
    "Kit Extra": {"type": "fixed", "value": 7500.0},
    "Kit Performance": {"type": "percent", "value": 0.30},
    "Kit Sospensioni": {"type": "fixed", "value": 7500.0},
    "Estetica Generale": {"type": "fixed", "value": 5000.0},
    "Swap": {"type": "fixed", "value": 700000.0},
    "Revisione": {"type": "fixed", "value": 62000.0},
}

# --- DATABASE IN-MEMORY ---
DB = {
    "weekly_revenue": 0.0,
    "total_revenue": 0.0,
    "member_sales": {},
    "clients": {},
    "last_report_date": "",
}

def parse_number(raw: str) -> float:
    cleaned = raw.strip().lower().replace(" ", "").replace(",", ".")
    if cleaned.endswith("k"):
        return float(cleaned[:-1]) * 1000.0
    if cleaned.endswith("m"):
        return float(cleaned[:-1]) * 1_000_000.0
    return float(cleaned)

# --- FUNZIONE GENERAZIONE REPORT VENERDÌ ---
def generate_friday_report(guild):
    text = "### 📊 REPORT SETTIMANALE OFFICINA — ENVEART\n"
    text += "> *Riepilogo incassi, lista clienti e spettanze staff.*\n\n"

    text += "**🧾 LISTA CLIENTI SERVITI (SETTIMANA):**\n```ansi\n"
    if not DB["clients"]:
        text += "Nessun cliente registrato questa settimana.\n"
    else:
        sorted_clients = sorted(DB["clients"].items(), key=lambda x: x[1], reverse=True)
        for client_name, spent in sorted_clients:
            text += f"• {client_name:<25} | Spesa Totale: ${spent:,.2f}\n"
    text += "```\n"

    text += "**🔧 RICAVATO E PERCENTUALI MECCANICI:**\n```ansi\n"
    total_stipendi = 0.0
    has_sales = False

    members = guild.members if guild else []
    for member in members:
        if member.bot:
            continue

        best_role_name = "Nessun Ruolo"
        best_percent = 0.0

        for role in member.roles:
            if role.id in ROLES_CONFIG:
                if ROLES_CONFIG[role.id]["percent"] > best_percent:
                    best_percent = ROLES_CONFIG[role.id]["percent"]
                    best_role_name = ROLES_CONFIG[role.id]["name"]

        user_sales = DB["member_sales"].get(str(member.id), 0.0)
        if user_sales > 0 or best_percent > 0:
            has_sales = True
            guadagno = user_sales * best_percent
            total_stipendi += guadagno
            text += f"- {member.display_name} [{best_role_name} - {int(best_percent*100)}%]\n"
            text += f"  Ricavato: ${user_sales:,.2f} -> Spettanza:${guadagno:,.2f}\n"

    if not has_sales:
        text += "Nessuna attività registrata dallo staff.\n"

    text += "```\n"
    text += f"**💰 Fatturato Settimanale Officina:** `${DB['weekly_revenue']:,.2f}`\n"
    text += f"**💸 Totale Stipendi da Pagare:** `${total_stipendi:,.2f}`"
    return text

# --- TASK AUTOMATICO OGNI VENERDÌ ---
@tasks.loop(minutes=30)
async def friday_report_task():
    now = datetime.now(timezone.utc)
    today_str = now.strftime("%Y-%m-%d")

    if now.weekday() == 4 and now.hour >= 18 and DB["last_report_date"] != today_str:
        guild = bot.get_guild(GUILD_ID)
        if guild:
            channel = guild.get_channel(REPORT_CHANNEL_ID)
            if channel:
                report = generate_friday_report(guild)
                if len(report) > 2000:
                    for i in range(0, len(report), 1950):
                        await channel.send(report[i:i+1950])
                else:
                    await channel.send(report)

                DB["last_report_date"] = today_str
                DB["weekly_revenue"] = 0.0
                DB["member_sales"] = {}
                DB["clients"] = {}

@friday_report_task.before_loop
async def before_friday_task():
    await bot.wait_until_ready()

# --- EVENTO ON_READY ---
@bot.event
async def on_ready():
    print(f'Bot Officina connesso come: {bot.user}')
    try:
        guild = discord.Object(id=GUILD_ID)
        bot.tree.copy_global_to(guild=guild)
        synced = await bot.tree.sync(guild=guild)
        print(f"Comandi sincronizzati: {len(synced)}")
    except Exception as e:
        print(f"Errore sincronizzazione: {e}")

    if not friday_report_task.is_running():
        friday_report_task.start()

# --- FINESTRA POP-UP (MODAL) ---
class FatturaModal(discord.ui.Modal):
    def __init__(self, item_name: str, config: dict, original_message: discord.Message):
        super().__init__(title=f"Fattura: {item_name[:35]}")
        self.item_name = item_name
        self.config = config
        self.original_message = original_message

        if config["type"] == "percent":
            self.valore_input = discord.ui.TextInput(
                label="Importo base intervento (es. 100k o 50000)",
                placeholder="Es: 100k",
                required=True,
                min_length=1,
                max_length=15,
            )
            self.quantita_input = discord.ui.TextInput(
                label="Quantità",
                placeholder="Es: 1",
                default="1",
                required=True,
                min_length=1,
                max_length=4,
            )
        else:
            self.quantita_input = discord.ui.TextInput(
                label="Quantità (inserisci un numero)",
                placeholder="Es: 2",
                required=True,
                min_length=1,
                max_length=4,
            )
            self.valore_input = None

        self.cliente_input = discord.ui.TextInput(
            label="Nome Cliente (o Targa / Azienda)",
            placeholder="Es: Mario Rossi",
            required=True,
            min_length=2,
            max_length=40,
        )

        self.add_item(self.quantita_input)
        if self.valore_input is not None:
            self.add_item(self.valore_input)
        self.add_item(self.cliente_input)

    async def on_submit(self, interaction: discord.Interaction):
        try:
            qty = int(self.quantita_input.value.strip())
            if qty <= 0:
                raise ValueError
        except ValueError:
            await interaction.response.send_message(
                "❌ Inserisci una quantità intera valida maggiore di 0.",
                ephemeral=True,
            )
            return

        client_name = self.cliente_input.value.strip().title()
        user_id = str(interaction.user.id)

        if self.config["type"] == "percent":
            try:
                base_amount = parse_number(self.valore_input.value)
                if base_amount <= 0:
                    raise ValueError
            except ValueError:
                await interaction.response.send_message(
                    "❌ Inserisci un importo base valido (es. `100k` o `50000`).",
                    ephemeral=True,
                )
                return

            pct = self.config["value"]
            total_price = base_amount * pct * qty
            dettaglio = f"{qty} × ({int(pct*100)}% di ${base_amount:,.2f})"
        else:
            unit_price = self.config["value"]
            total_price = unit_price * qty
            dettaglio = f"{qty} × ${unit_price:,.2f}"

        DB["total_revenue"] += total_price
        DB["weekly_revenue"] += total_price
        DB["member_sales"][user_id] = DB["member_sales"].get(user_id, 0.0) + total_price
        DB["clients"][client_name] = DB["clients"].get(client_name, 0.0) + total_price

        embed = discord.Embed(
            title="🔧 FATTURA OFFICINA REGISTRATA",
            description=f"> Registrata da {interaction.user.mention}",
            color=0xE67E22,
        )
        embed.add_field(name="Cliente", value=f"`{client_name}`", inline=True)
        embed.add_field(name="Articolo", value=f"`{self.item_name}`", inline=True)
        embed.add_field(name="Dettaglio Calcolo", value=f"`{dettaglio}`", inline=True)
        embed.add_field(name="TOTALE DA PAGARE", value=f"**`${total_price:,.2f}`**", inline=False)
        embed.set_footer(text="Officina EnveArt • Sistema Gestionale")

        await interaction.response.send_message(embed=embed, ephemeral=False)

        try:
            await self.original_message.edit(view=OfficinaView())
        except Exception:
            pass

# --- MENU A TENDINA LISTINO ---
class OfficinaSelect(discord.ui.Select):
    def __init__(self):
        options = []
        for item_name, cfg in OFFICINA_MENU.items():
            desc = (
                f"Percentuale: {int(cfg['value']*100)}%"
                if cfg["type"] == "percent"
                else f"Prezzo unitario: ${cfg['value']:,.2f}"
            )
            options.append(
                discord.SelectOption(
                    label=item_name,
                    description=desc,
                    value=item_name,
                    emoji="🛠️",
                )
            )

        super().__init__(
            placeholder="Scegli un articolo o intervento dal listino...",
            min_values=1,
            max_values=1,
            options=options,
        )

    async def callback(self, interaction: discord.Interaction):
        selected_item = self.values[0]
        cfg = OFFICINA_MENU[selected_item]
        await interaction.response.send_modal(
            FatturaModal(item_name=selected_item, config=cfg, original_message=interaction.message)
        )

class OfficinaView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)
        self.add_item(OfficinaSelect())

# --- COMANDO /LISTINO ---
@bot.tree.command(name="listino", description="Apre il pannello listino dell'officina con calcolo quantità")
async def listino(interaction: discord.Interaction):
    await interaction.response.defer(ephemeral=False)

    desc_listino = "Seleziona una voce dal menu qui sotto per inserire **Quantità** e **Nome Cliente**.\n\n**Listino Ufficiale:**\n"
    for item, cfg in OFFICINA_MENU.items():
        if cfg["type"] == "percent":
            desc_listino += f"• **{item}:** `{int(cfg['value']*100)}%`\n"
        else:
            desc_listino += f"• **{item}:** `${cfg['value']:,.2f}`\n"

    embed = discord.Embed(
        title="🛠️ LISTINO INTERVENTI & RICAMBI — OFFICINA ENVEART",
        description=desc_listino,
        color=0xE67E22,
    )
    embed.set_footer(text="Report automatico con clienti e percentuali ogni Venerdì.")
    await interaction.followup.send(embed=embed, view=OfficinaView())

# --- COMANDO /REPORT_SETTIMANALE ---
@bot.tree.command(name="report_settimanale", description="Visualizza subito la lista clienti e i ricavati della settimana")
async def report_settimanale(interaction: discord.Interaction):
    await interaction.response.defer(ephemeral=False)
    report = generate_friday_report(interaction.guild)
    if len(report) > 2000:
        for i in range(0, len(report), 1950):
            await interaction.followup.send(report[i:i+1950])
    else:
        await interaction.followup.send(report)

# --- AVVIO BOT ---
TOKEN = os.getenv("DISCORD_TOKEN")
if TOKEN:
    keep_alive()
    bot.run(TOKEN, reconnect=True)
else:
    print("ERRORE CRITICO: Variabile DISCORD_TOKEN mancante!")