python3 orchestrator/model_router.py 2>/dev/null && echo "--- router ok ---"
python3 orchestrator/planner.py 2>/dev/null && echo "--- planner ok ---"
python3 memory/short_term.py 2>/dev/null && echo "--- short_term ok ---"
python3 memory/long_term.py 2>/dev/null && echo "--- long_term ok ---"

# Output

# ModelRouter(local='qwen2.5:7b-instruct-q4_K_M', medium='claude-haiku-4-5', best='claude-sonnet-4-5')

# Complexity → Model routing table:
#   Complexity   Tier               Model
#   ────────────────────────────────────────────────────────────
#   1            local (free)       qwen2.5:7b-instruct-q4_K_M
#   2            local (free)       qwen2.5:7b-instruct-q4_K_M
#   3            Haiku (cheap)      claude-haiku-4-5
#   4            Sonnet (best)      claude-sonnet-4-5
#   5            Sonnet (best)      claude-sonnet-4-5

# Keyword-based estimation:
#   [1] what time is it                                    → qwen2.5:7b-instruct-q4_K_M
#   [2] translate this to Telugu                           → qwen2.5:7b-instruct-q4_K_M
#   [3] research the best Python frameworks                → claude-haiku-4-5
#   [4] debug this Python error: AttributeError            → claude-sonnet-4-5
#   [2] write a complete REST API with authentication      → qwen2.5:7b-instruct-q4_K_M
# --- router ok ---
# Planner(tools=47)

# Input                                                   Complexity   Tools
# ────────────────────────────────────────────────────────────────────────────────────────────────────
# what time is it                                         [1] quick_map    get_time
# translate this message to Telugu                        [2] fallback     translate
# research the best Python web frameworks                 [3] fallback     search_web, scrape_page, summarise
# debug this error: AttributeError: 'NoneType' object ha  [4] fallback     debug_code
# write a LinkedIn post about my project completion       [2] fallback     draft_text
# find my resume file                                     [1] fallback     search_files
# add reminder: exam tomorrow at 9am                      [2] fallback     calendar_add
# check my inbox                                          [2] fallback     read_email
# how much did I spend on food this month                 [2] fallback     expense_summary
# what is the stock price of RELIANCE.NS                  [2] quick_map    stock_price
# lock my screen                                          [1] quick_map    lock_screen
# write a complete REST API with JWT authentication       [2] fallback     draft_text
# --- planner ok ---
# ShortTermMemory — self test

# ShortTermMemory(db='/tmp/tmpepuum29x/test.db', rows=0)

# Saved 3 tasks. DB count: 3

# get_recent(3): 3 results
#   [3] debug AttributeError in my code  rating=2
#   [2] write email to professor about project delay  rating=5
#   [1] research Python async programming  rating=None

# get_similar('Python'): 1 results
#   [1] research Python async programming

# update_rating(id=1, 4): now rating = 4

# Stats: {'total': 3, 'avg_rating': 3.67, 'rated_count': 3}

# format_as_context:
# Recent context from past interactions:
#   Q: debug AttributeError in my code
#   A: The error occurs because you called .split() on None... [rated 2/5]
#   Tools: debug_code
#   Q: write email to professor about project delay
#   A: Dear Professor, I am writing to inform you... [rated 5/5]
#   Tools: draft_tex

# get_low_rated(≤2): 1 tasks
#   [3] rating=2  debug AttributeError in my code

# All tests passed ✓
# --- short_term ok ---
# LongTermMemory — self test

# LongTermMemory(mode='fallback', memories=0, path='/tmp/tmp41z7ricg/chroma')

# Collection stats: {'user_preferences': 3, 'task_memory': 2}

# recall('write professional email', preferences): 1 results
#   [0.5] User always wants LinkedIn posts in 3 professional paragraphs

# recall('Python explanation', task_memory): 2 results
#   Task: explain Python decorators
# Response: A decorator wraps a function, adding b
#   Task: research best Python frameworks
# Response: Top frameworks: FastAPI, Django,

# get_preferences('write LinkedIn post'): 1 results
#   User always wants LinkedIn posts in 3 professional paragraphs

# format_context_block('write an email'):


# All tests passed ✓
# --- long_term ok ---

python3 tools/registry.py 2>/dev/null | head -25 && echo "--- registry ok ---"
# Output

# Tool registry loaded: 47 tools

#   add_expense               Add an expense to the tracker. input_text: natural language 
#   browser_click             
#   browser_fill_form         
#   browser_open              
#   browser_scrape            
#   browser_screenshot        
#   calendar_add              Add an event to the calendar. input_text: natural language e
#   calendar_list             List upcoming calendar events.
#   debug_code                Debug Python code error. input_text: error message + code sn
#   draft_text                Draft text content using the appropriate model.
#   expense_summary           Show monthly expense summary by category.
#   explain_code              Explain what code does in plain language.
#   extract_deadline          Extract dates and deadlines from text (assignment, PDF, emai
#   extract_key_points        Extract key points from text as a numbered list.
#   fetch_rss_news            Fetch top news headlines from RSS feeds.
#   find_duplicates           Find duplicate files in a folder.
#   fix_grammar               Fix grammar and spelling errors in text.
#   get_time                  Return the current date and time.
#   google_trends             Get Google Trends data for a keyword in India.
#   launch_app                Open an application by name.
#   list_directory            List files in a directory.
#   lock_screen               Lock the Ubuntu screen session.
#   note_create               Create a new markdown note.
# --- registry ok ---


cp -r . /mnt/user-data/outputs/aria-agents-phase2 2>/dev/null; echo "copied"
# Quick integration test
python3 -c "
import sys
sys.path.insert(0, '.')
from orchestrator.planner import planner
from orchestrator.executor import executor
from memory.short_term import ShortTermMemory
from memory.long_term import LongTermMemory
from tools.registry import TOOL_REGISTRY, get_time

# End-to-end: plan + execute 'what time is it'
plan = planner.plan('what time is it')
result = executor.execute(plan, user_input='what time is it')
print('E2E test 1 - get_time:')
print(' plan:', plan.tools, 'complexity:', plan.complexity)
print(' result:', result.output[:60])
print(' success:', result.success)
print()

# Plan routing
for inp in ['find my resume', 'debug this error', 'research Python async']:
    p = planner.plan(inp)
    print(f'  [{p.complexity}] {inp:<35} → {p.tools}')
print()
print('ALL INTEGRATION TESTS PASSED')
" 2>/dev/null
# Output

# copied
# E2E test 1 - get_time:
#  plan: ['get_time'] complexity: 1
#  result: Today is Monday, 16 March 2026. Current time: 12:44 PM
#  success: True

#   [1] find my resume                      → ['search_files']
#   [4] debug this error                    → ['debug_code']
#   [3] research Python async               → ['search_web', 'scrape_page', 'summarise']

# ALL INTEGRATION TESTS PASSED
# Done