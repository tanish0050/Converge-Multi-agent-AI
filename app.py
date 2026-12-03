
import streamlit as st
import time

from agents import agent_system

st.set_page_config(
    page_title="NEXUS | Operations Workspace",
    page_icon="◆",
    layout="wide",
    initial_sidebar_state="expanded"
)

# CUSTOM DESIGN
st.markdown("""
<style>
@import url('https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700;800&display=swap');

html, body, [class*="css"] {
    font-family: 'Inter', sans-serif;
}

.stApp {
    background: #080C18;
    color: #E8ECF5;
}

[data-testid="stSidebar"] {
    background: #0D1425;
    border-right: 1px solid #202B42;
}

.block-container {
    max-width: 1250px;
    padding-top: 2rem;
}

.hero {
    padding: 28px;
    border: 1px solid #253451;
    border-radius: 18px;
    background: linear-gradient(120deg, #111D36, #17142F);
    margin-bottom: 25px;
}

.hero h1 {
    font-size: 34px;
    color: #F3F6FF;
    margin-bottom: 8px;
}

.hero p {
    color: #9CAAC3;
    font-size: 14px;
}

.metric {
    background: #111A2C;
    border: 1px solid #263650;
    padding: 20px;
    border-radius: 14px;
}

.metric h2 {
    color: #6EDCF3;
    font-size: 25px;
}

.metric p {
    color: #9AA9C1;
    font-size: 13px;
}

.agent-card {
    background: #101A2D;
    border: 1px solid #263650;
    border-radius: 12px;
    padding: 16px;
    margin-bottom: 10px;
}

.agent-title {
    font-weight: 600;
    color: #E8EEFF;
}

.agent-desc {
    color: #93A4BE;
    font-size: 12px;
}

.stButton button {
    background: linear-gradient(90deg,#6657E8,#287BCB);
    color: white;
    border: none;
    border-radius: 9px;
    font-weight: 600;
    height: 45px;
}

.stTextArea textarea {
    background: #111A2C;
    color: white;
    border: 1px solid #30405C;
    border-radius: 10px;
}
</style>
""", unsafe_allow_html=True)


# SIDEBAR
with st.sidebar:
    st.markdown("## ◆ NEXUS")
    st.caption("OPERATIONS WORKSPACE")
    st.divider()

    page = st.radio(
        "WORKSPACE",
        ["Dashboard", "Task History", "Settings"],
        label_visibility="collapsed"
    )

    st.divider()
    st.caption("SYSTEM")
    st.markdown("● All services configured")
    st.caption("Version 1.0.0")


if "history" not in st.session_state:
    st.session_state.history = []

if "result" not in st.session_state:
    st.session_state.result = None


# DASHBOARD
if page == "Dashboard":

    st.markdown("""
    <div class="hero">
        <h1>Operations Workspace</h1>
        <p>Plan, research, execute and validate complex tasks
        from one unified workspace.</p>
    </div>
    """, unsafe_allow_html=True)

    c1, c2, c3 = st.columns(3)

    with c1:
        st.markdown("""
        <div class="metric">
        <h2>04</h2>
        <p>Specialized Agents</p>
        </div>
        """, unsafe_allow_html=True)

    with c2:
        st.markdown("""
        <div class="metric">
        <h2>01</h2>
        <p>Workflow Pipeline</p>
        </div>
        """, unsafe_allow_html=True)

    with c3:
        st.markdown("""
        <div class="metric">
        <h2>24/7</h2>
        <p>Workspace Availability*</p>
        </div>
        """, unsafe_allow_html=True)

    st.markdown("### Create a new task")
    st.caption("Describe the outcome you want to achieve.")

    task = st.text_area(
        "Task description",
        placeholder="Example: Research emerging AI technologies, compare their applications and prepare a detailed report.",
        height=130,
        label_visibility="collapsed"
    )

    col1, col2 = st.columns([1, 4])

    with col1:
        run = st.button("▶  Run workflow", use_container_width=True)

    if run:

        if not task.strip():
            st.warning("Please enter a task first.")

        else:
            statuses = {
                "planner": "Planning",
                "researcher": "Research",
                "executor": "Execution",
                "verifier": "Verification"
            }

            with st.status(
                "Processing your request...",
                expanded=True
            ) as status_box:

                progress = st.progress(0)
                state_updates = {}
                steps = list(statuses.keys())

                try:
                    initial_state = {
                        "task": task,
                        "plan": "",
                        "research": "",
                        "execution": "",
                        "verification": "",
                        "final_result": "",
                        "status": "Started"
                    }

                    for event in agent_system.stream(
                        initial_state,
                        stream_mode="updates"
                    ):
                        for node, values in event.items():
                            state_updates.update(values)

                            if node in statuses:
                                position = steps.index(node) + 1

                                st.write(
                                    f"✓ {statuses[node]} completed"
                                )

                                progress.progress(
                                    position / len(steps)
                                )

                    final_result = state_updates.get(
                        "final_result", ""
                    )

                    if not final_result:
                        raise RuntimeError(
                            "No final output was generated."
                        )

                    status_box.update(
                        label="Task completed successfully",
                        state="complete",
                        expanded=False
                    )

                    st.session_state.result = final_result

                    st.session_state.history.insert(
                        0,
                        {
                            "task": task,
                            "result": final_result
                        }
                    )

                except Exception as e:
                    status_box.update(
                        label="Workflow failed",
                        state="error"
                    )
                    st.error(f"Error: {e}")

    # FINAL RESULT
    if st.session_state.result:

        st.divider()
        st.markdown("### Final Deliverable")

        st.markdown(
            st.session_state.result
        )

        st.download_button(
            "Download report",
            data=st.session_state.result,
            file_name="research_report.md",
            mime="text/markdown"
        )


# HISTORY
elif page == "Task History":

    st.title("Task History")
    st.caption("Review your recent workspace activity.")

    if not st.session_state.history:
        st.info("No tasks completed yet.")

    for item in st.session_state.history:
        with st.expander(item["task"]):
            st.markdown(item["result"])


# SETTINGS
elif page == "Settings":

    st.title("Workspace Settings")

    st.write("Application preferences")

    st.selectbox(
        "Default report format",
        ["Markdown", "Text"]
    )

    st.selectbox(
        "Execution mode",
        ["Sequential", "Parallel (coming soon)"]
    )

    st.info(
        "Provider credentials are configured "
        "securely through environment variables."
    )
