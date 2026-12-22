
import random

def play_game(user_choice):
    choices = ["stone", "paper", "scissors"]
    if user_choice.lower() not in choices:
        return {"error": "Invalid choice. Please pick stone, paper, or scissors."}
    
    ai_choice = random.choice(choices)
    
    result = ""
    if user_choice.lower() == ai_choice:
        result = "Tie"
    elif (user_choice.lower() == "stone" and ai_choice == "scissors") or \
         (user_choice.lower() == "paper" and ai_choice == "stone") or \
         (user_choice.lower() == "scissors" and ai_choice == "paper"):
        result = "User wins"
    else:
        result = "AI wins"
        
    return {"user_choice": user_choice, "ai_choice": ai_choice, "result": result}
