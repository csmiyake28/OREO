import sounddevice as sd
import numpy as np
import keyboard
import time 
import os 


from dotenv import load_dotenv
from faster_whisper import WhisperModel
from google import genai
from google.genai import types, errors
import speech as speech


load_dotenv()  # Load environment variables from .env file

client = genai.Client(api_key=os.environ.get("GENAI_API_KEY"))



FALLBACK_MODELS = [
    "gemini-3.5-flash-lite",
    "gemini-3.6-flash",
    "gemini-3.1-flash-lite",
    "gemini-3.8-flash",
    "gemini-1.5-flash-lite",
    "gemini-1.5-flash",
    "gemini-2.1-flash-lite"

]


sample_rate = 16000 #16k Hz 
recorded_chunks = []
is_recording = False
message = " "

# Load the model once at the start so it doesn't delay recording later
model = WhisperModel("base", device="cpu", compute_type="int8")


def choose_persona_and_voice_sample(): 
    print("Choose a persona:")
    print("f = Darth Vader")
    print("b = Barack Obama")
    print("c = Donald Trump")
    print("You have 5 seconds: ", end="", flush=True)

    ready, _, _ = select.select([sys.stdin], [], [], 5)

    if ready:
        input_choice = sys.stdin.readline().strip().lower()
    else:
        input_choice = ""

    if input_choice == 'f':
        persona = "You are Darth Vader"
        voice_sample_path = Path.cwd() / "voice_choice" / "voice_sample (2).wav"
    elif input_choice == 'b':
        persona = "You are Barack Obama"
        voice_sample_path = Path.cwd() / "voice_choice" / "voice_sample (2).wav"
    elif input_choice == 'c':
        persona = "Act as if you were Donald Trump!"
        voice_sample_path = Path.cwd() / "voice_choice" / "voice_sample (2).wav"
    else:
        print("\nNo valid persona selected. Defaulting to Darth Vader.")
        persona = "You are Darth Vader"
        voice_sample_path = Path.cwd() / "voice_choice" / "voice_sample.wav"

    return persona, voice_sample_path
    



def start_recording():
    # 1. Bring the global variables into this function's scope
    global is_recording, recorded_chunks

    with sd.InputStream(callback=audio_callback, channels=1, samplerate=sample_rate):
        Continue = True
        while Continue:


            if not is_recording:
                print("Recording started ... Press 'r' again to stop.")
                recorded_chunks.clear()  # 2. Safely empty the list without breaking the reference
                is_recording = True
            keyboard.wait('r')
            if  is_recording:
                is_recording = False
                print("Recording stopped.")
                
                # 3. Prevent the ValueError crash if the list is empty
                if len(recorded_chunks) > 0:
                    audio_data = np.concatenate(recorded_chunks, axis=0)
                    audio_array = np.squeeze(audio_data).astype(np.float32)

                    segments, info = model.transcribe(audio_array, beam_size=5)

                    #concatenate the segments into a single message and return that as the message
                    for segment in segments:
                        message = segment.text
                        return message
                        
                    Continue = False  # Stop the loop after transcription
                else:
                    print("No audio captured.")
            
            # Wait for the user to lift their finger off 'r' before looping again
            # This completely replaces the need for time.sleep(0.5)
            while keyboard.is_pressed('r'):
                time.sleep(0.05)

def audio_callback(indata, frames, time, status):
    """This function runs continuously in the background, capturing audio chunks."""
    if is_recording:
        # Append a copy of the incoming audio to our list
        recorded_chunks.append(indata.copy())

# we need to work on getting it sent to an AI now


def ask_oreo(client, message, persona):
    for model_name in FALLBACK_MODELS:
        try:
            response = client.models.generate_content(
                model=model_name,
                contents=message,
                config=types.GenerateContentConfig(
                    system_instruction=persona,
                    temperature=0.7,
                    max_output_tokens=150
                )
            )
            return response.text
            
        except errors.ServerError as e:
            print(f"⚠️ {model_name} is overloaded (503). Switching to backup model...")
        except errors.APIError as e:
            print(f"⚠️ API issue on {model_name} ({e.code}). Trying next...")
            
    return "All my cloud brains are congested right now. Try again in a minute."



def get_reply(reply):
    return reply



if __name__ == "__main__":

    rep = True
    
    speech.warmup()  # Preload the model and voice latents at startup

    persona, voice_sample_path = choose_persona_and_voice_sample()  # Get the persona and voice sample paths from the user


    while rep:
        
        message = start_recording()
        print(message)

    

        #persona_choice()

        reply = ask_oreo(client, message, persona)

        # this allows us to see what it will say before it says it.
        print(reply)

        speech.stream_speech(reply, language="English")  # Stream the reply as speech

        question = input("Do you want to continue? (y/n): ")

        if question == 'y':
            rep = True
        else:
            rep = False


    
