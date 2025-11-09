#!/usr/bin/env python3
"""
Property Insights Assistant v22 - Streamlit Web App

Fixes from v21:
- ✅ Normalize both user filters and df values for consistent matching.
- ✅ Area filter less aggressive (no repeated block prompts).
- ✅ Added debug logging of filters for easier troubleshooting.
- ✅ Price optional, works only if given.
"""

import os, re, asyncio, time
import pandas as pd
from typing import Optional, Dict, Any, List
from dotenv import load_dotenv
import streamlit as st
from rapidfuzz import fuzz, process

st.set_page_config(page_title="Ali — Property Insights Assistant", layout="wide")

# Agent SDK
from agents import Agent, AsyncOpenAI, Runner, OpenAIChatCompletionsModel, set_tracing_disabled, function_tool
from agents.run import RunConfig

# -------------------- CONFIG --------------------
DATA_PATH = "property_data.csv"
PRICE_SCALE = {
    "k": 1_000,
    "lac": 100_000, "lacs": 100_000, "lakh": 100_000, "lakhs": 100_000,
    "m": 1_000_000, "mn": 1_000_000, "million": 1_000_000,
    "crore": 10_000_000
}
DEFAULT_LIMIT = 50

# -------------------- ENV & MODEL --------------------
set_tracing_disabled(disabled=True)
load_dotenv()
API_KEY = os.environ.get("GEMINI_API_KEY")
if not API_KEY:
    raise RuntimeError("Set GEMINI_API_KEY in your environment (.env)")

external_client = AsyncOpenAI(
    api_key=API_KEY,
    base_url="https://generativelanguage.googleapis.com/v1beta/openai/"
)
model = OpenAIChatCompletionsModel(
    model="gemini-2.0-flash",
    openai_client=external_client
)
run_config = RunConfig(model=model, model_provider=external_client, tracing_disabled=True)

# -------------------- LOAD CSV --------------------
df = pd.read_csv(DATA_PATH)
df.columns = [c.strip().lower().replace(" ", "").replace("_", "") for c in df.columns]
for col in df.select_dtypes(include=["object"]).columns:
    df[col] = df[col].fillna("").astype(str).str.strip().str.lower()

if "price" in df.columns:
    def safe_float(x):
        try:
            s = str(x).lower().replace(",", "").replace("pkr", "").replace("$", "").strip()
            return float(re.findall(r"[\d\.]+", s)[0])
        except Exception:
            return 0.0
    df["price"] = df["price"].apply(safe_float)

# -------------------- UTILS --------------------
def normalize_text(val: str) -> str:
    if pd.isna(val): return ""
    return str(val).strip().lower()

def parse_human_number(s: str) -> Optional[float]:
    if not s: return None
    s_clean = str(s).strip().lower().replace(",", "")
    m = re.match(r"^([\d\.]+)\s*([a-z]*)$", s_clean)
    if m:
        num = float(m.group(1)); suffix = m.group(2)
        return num * PRICE_SCALE.get(suffix, 1)
    try: return float(s_clean)
    except: return None

def fuzzy_best(user_text: str, candidates: List[str], threshold: int = 70, topn:int=3):
    if not user_text or not candidates: return None
    matches = process.extract(user_text, candidates, scorer=fuzz.WRatio, limit=topn)
    matches = [(m[0], m[1]) for m in matches if m[1] >= threshold]
    if not matches: return None
    if len(matches) == 1: return matches[0][0]
    return [m[0] for m in matches]

# -------------------- TOOLS --------------------
@function_tool
async def convert_amount(text: str) -> float:
    val = parse_human_number(text)
    return float(val if val is not None else 0.0)

@function_tool
async def search_properties(
    projname: str = "", blkname: str = "", areaname: str = "",
    propfor: str = "", proptype: str = "", propcat: str = "",
    propsize: str = "", min_price: float = 0.0, max_price: float = 0.0,
    limit: int = DEFAULT_LIMIT
) -> List[Dict[str, Any]]:

    results = df.copy()

    # --- Area ---
    user_area = normalize_text(projname or areaname or blkname)
    if user_area:
        all_areas = set(df.get("projname", [])).union(df.get("blkname", []), df.get("areaname", []))
        all_areas = [a for a in all_areas if a]
        match = fuzzy_best(user_area, all_areas, threshold=70, topn=3)

        
    if proptype:
        pt = normalize_text(proptype)
        match = fuzzy_best(pt, df["proptype"].unique().tolist(), threshold=65)
        if isinstance(match, str):
            results = results[results["proptype"].str.contains(match, na=False)]

    # --- Optionals ---
    if propcat:
        pc = normalize_text(propcat)
        match = fuzzy_best(pc, df["propcat"].unique().tolist(), threshold=65)
        if isinstance(match, str):
            results = results[results["propcat"].str.contains(match, na=False)]

    if propsize:
        ps = normalize_text(propsize)
        results = results[results["propsize"].str.contains(ps, na=False)]

    if min_price:
        results = results[results["price"] >= min_price]
    if max_price:
        results = results[results["price"] <= max_price]

    # --- Debug ---
    st.write("🔎 Applied Filters:", {
        "area": user_area, "propfor": propfor, "proptype": proptype,
        "propcat": propcat, "propsize": propsize,
        "min_price": min_price, "max_price": max_price
    })

    # --- Output ---
    if "price" in results.columns:
        results = results.sort_values(by="price", ascending=True, kind="stable")

    cols = [c for c in ["propid","projname","blkname","areaname","propfor","price","proptype","propcat","propsize"] if c in results.columns]
    out = results.head(limit if limit>0 else len(results))[cols].fillna("").to_dict(orient="records")
    if len(out):
        try: st.session_state["last_results"] = out
        except Exception: pass
        return out
    else:
        out = [{"note":"No matches. Try widening filters (area/price/type)."}]
        try: st.session_state["last_results"] = out
        except Exception: pass
        return out

async def _summarize_results(results: list, show_all: bool=False) -> str:
    if not results:
        return "No properties found."
    if "error" in results[0]:
        return results[0]["error"]
    if "note" in results[0]:
        return results[0]["note"]
    if "need_user_choice" in results[0]:
        return f"I found multiple possible areas: {', '.join(results[0]['need_user_choice'])}. Which one do you mean?"

    total = len(results)
    # if user said "show all", show_all=True
    # otherwise show only 10 max
    shown = results if show_all or total <= 10 else results[:10]

    lines = [f"Found {total} properties:"]
    for r in shown:
        loc = ", ".join([x for x in [r.get("projname",""), r.get("blkname",""), r.get("areaname","")] if x])
        price = r.get("price", "N/A")
        try:
            price = f"{float(price):,.0f}"
        except:
            pass
        lines.append(
            f"- [ID {r.get('propid','-')}] {r.get('proptype','-')} • {loc or '—'}\n"
            f"  • For: {r.get('propfor','-')} | Cat: {r.get('propcat','-')} | Size: {r.get('propsize','-')}\n"
            f"  • Price: {price}\n"
        )

    if not show_all and total > 10:
        lines.append("… and more. You can type 'show all' to see all results.")

    return "\n".join(lines)

# Expose summarize_results as a FunctionTool for the agent, while keeping
# the implementation available as `_summarize_results` for direct calls from the app.
summarize_results = function_tool(_summarize_results)


# -------------------- AGENT --------------------
agent_instructions = (
    "You are Ali, a friendly Property Insights Assistant.\n"
    "- Always try to extract: purpose (Sale/Rent), general area, property type.\n"
    "- Once you have these 3, call search_properties immediately (price optional).\n"
    "- If search_properties returns `need_user_choice`, ask user to pick one option.\n"
    "- If no matches, suggest relaxing filters.\n"
    "- Always pass results to summarize_results before replying.\n"
)
agent = Agent("Property Insights Assistant", instructions=agent_instructions,
              tools=[convert_amount, search_properties, summarize_results])

st.markdown("""
<style>
body, .stApp {
    background-color: #0E1117;
    color: #E0E0E0;
}
.chat-container {
    display: flex;
    flex-direction: column;
    overflow-y: auto;
    height: 75vh;
    padding: 1rem;
    background-color: #1C1F26;
    border-radius: 10px;
    margin-bottom: 1rem;
}
.chat-message {
    margin-bottom: 1rem;
    padding: 0.75rem 1rem;
    border-radius: 10px;
    max-width: 80%;
    word-wrap: break-word;
}
.user-message {
    background-color: #005C4B;
    color: #fff;
    align-self: flex-end;
}
.bot-message {
    background-color: #262B34;
    color: #E0E0E0;
    align-self: flex-start;
}
.stTextInput > div > div > input {
    background-color: #1C1F26;
    color: white;
}
.stButton > button {
    background-color: #005C4B;
    color: white;
    border: none;
    border-radius: 6px;
}
.stButton > button:hover {
    background-color: #00755B;
}
</style>
""", unsafe_allow_html=True)

st.title("🏠 Ali — Property Insights Assistant")

# Initialize chat history
if "chat_history" not in st.session_state:
    st.session_state.chat_history = []

# Chat input
user_q = st.chat_input("Type your message...")

if user_q:
    st.session_state.chat_history.append({"role": "user", "content": user_q})

    # detect explicit user request to show all results
    show_all = True if "show all" in user_q.lower() else False

    # If user asked for 'show all' and we have previous results, short-circuit and summarize
    if show_all and "last_results" in st.session_state:
        try:
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            summary = loop.run_until_complete(_summarize_results(st.session_state["last_results"], show_all=True))
            loop.close()
        except Exception as e:
            summary = f"⚠️ Error summarizing results: {e}"

        st.session_state.chat_history.append({"role": "assistant", "content": summary})

    else:
        # Build prompt/context and run agent normally
        ctx = "\n".join([f"{m['role'].upper()}: {m['content']}" for m in st.session_state.chat_history])
        prompt = (f"CONTEXT:\n{ctx}\n\n" if ctx else "") + "USER: " + user_q

        # Run the agent with retry/backoff to handle transient API quota errors (429)
        max_retries = 3
        backoff = 1.0
        run_result = None
        last_exc = None
        reply = None
        for attempt in range(1, max_retries + 1):
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            try:
                run_result = loop.run_until_complete(Runner.run(agent, prompt, run_config=run_config))
                reply = getattr(run_result, "final_output", str(run_result))
                last_exc = None
                break
            except Exception as e:
                last_exc = e
                msg = str(e).lower()
                # Detect resource-exhausted / 429 messages from Vertex/Gemini
                if any(k in msg for k in ("resource exhausted", "resource_exhausted", "resourceexhausted", "429")):
                    if attempt < max_retries:
                        # wait and retry
                        time.sleep(backoff)
                        backoff *= 2
                        continue
                    else:
                        reply = "⚠️ API resource exhausted (429). I've retried several times but the service is temporarily unavailable. Please try again later."
                        break
                else:
                    # non-rate-limit error — don't retry
                    reply = f"⚠️ Error: {e}"
                    break
            finally:
                try:
                    loop.close()
                except Exception:
                    pass

        if reply is None and last_exc is not None:
            reply = f"⚠️ Error: {last_exc}"

        # If the agent (via tools) executed a search, we should have stored last_results.
        # Prefer summarizing those real results so the chat shows actual properties.
        if "last_results" in st.session_state:
            try:
                loop = asyncio.new_event_loop()
                asyncio.set_event_loop(loop)
                summary = loop.run_until_complete(_summarize_results(st.session_state["last_results"], show_all=show_all))
                loop.close()
                final_reply = summary
            except Exception as e:
                final_reply = reply
        else:
            final_reply = reply

        st.session_state.chat_history.append({"role": "assistant", "content": final_reply})

# Display chat messages
chat_html = '<div class="chat-container">'
for chat in st.session_state.chat_history:
    role_class = "user-message" if chat["role"] == "user" else "bot-message"
    chat_html += f'<div class="chat-message {role_class}">{chat["content"]}</div>'
chat_html += '</div>'

st.markdown(chat_html, unsafe_allow_html=True)

# Auto-scroll using a small trick
st.markdown("""
<script>
var chatContainer = window.parent.document.querySelector('.chat-container');
if(chatContainer){
    chatContainer.scrollTop = chatContainer.scrollHeight;
}
</script>
""", unsafe_allow_html=True)

# removed caption to avoid Streamlit chat clipping
# st.caption("💬 Ali — powered by Gemini and property_data.csv")

