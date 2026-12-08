"""Question bank for the staged assessment, transcribed from the HR PDFs.

Sources: Mechanical_Assessment_QA_Master, Electrical_Assessment_QA_Master,
Electronics_Assessment_Bull_Machines, Bull_Mindset_Quiz_Answer_Key, GK_Quiz_Answer_Key.

Aptitude: no source paper was supplied. Five sample questions are loaded as
PLACEHOLDERS (updated_by = "sample") so the flow can be tested. Replace them
with the real Aptitude paper through the admin console (Excel upload, section = Aptitude).

Text corrections made while transcribing (spelling only, no change of meaning or key):
  GK: "Charles Babage" -> "Charles Babbage"; "Rudolf Diese" -> "Rudolf Diesel";
      "420 km/h 2" -> "420 km/h" (stray footnote mark); "Aluminum" -> "Aluminium";
      Q10 option grammar ("Forces converge ...").
  Mindset 14: "feed back" -> "feedback".
"""
import re
from datetime import datetime, timezone

SEC_APT = "Aptitude"
SEC_MIND = "Mindset"
SEC_GK = "General Knowledge"
SEC_MECH = "Technical - Mechanical"
SEC_ELEC = "Technical - Electrical"
SEC_ELN = "Technical - Electronics"

# (topic, question, [options A-D], key letter)
MECHANICAL = [
    ("Engineering Mechanics", "Which of the following quantities is a vector quantity?",
     ["Mass", "Volume", "Force", "Temperature"], "C"),
    ("Engineering Mechanics", "What is the SI unit of force?",
     ["Newton (N)", "Joule (J)", "Pascal (Pa)", "Kilogram (kg)"], "A"),
    ("Engineering Mechanics", "What is the relationship between mass and weight?",
     ["They are the same", "Mass is the amount of matter; weight is the force due to gravity",
      "Weight is the amount of matter; mass is the force due to gravity", "They are unrelated"], "B"),
    ("Engineering Mechanics",
     "By Newton's first law, an object stays at rest or in uniform motion unless acted upon by ____.",
     ["An unbalanced force", "A balanced force", "Friction", "Gravity"], "A"),
    ("Thermodynamics", "What is the primary focus of thermodynamics?",
     ["Study of heat and temperature only", "Study of energy and its transformations",
      "Study of thermal conductivity", "Study of mechanical properties of materials"], "B"),
    ("Thermodynamics", "Which law states that energy cannot be created or destroyed, only transformed?",
     ["Zeroth Law", "Second Law", "First Law", "Third Law"], "C"),
    ("Thermodynamics", "Which process involves no heat transfer into or out of the system?",
     ["Isothermal", "Adiabatic", "Isobaric", "Isochoric"], "B"),
    ("Fluid Mechanics", "Which fluid property describes resistance to flow?",
     ["Density", "Viscosity", "Surface tension", "Buoyancy"], "B"),
    ("Fluid Mechanics", "Which flow has smooth, orderly movement of particles in parallel layers?",
     ["Laminar", "Turbulent", "Transitional", "Steady"], "A"),
    ("Fluid Mechanics", "Which equation relates pressure, velocity and elevation in a fluid flow?",
     ["Newton's Second Law", "Pascal's Law", "Bernoulli's Equation", "Archimedes' Principle"], "C"),
    ("Materials Science", "What is the primary focus of materials science?",
     ["Studying the properties of materials", "Designing new materials",
      "Understanding material behavior", "All of the above"], "D"),
    ("Materials Science", "Which of the following is not a primary classification of materials?",
     ["Metals", "Polymers", "Ceramics", "Solids"], "D"),
    ("Materials Science", "What is the primary bonding mechanism in metals?",
     ["Ionic", "Covalent", "Metallic", "Van der Waals"], "C"),
    ("Machine Design", "What is the primary goal of machine design?",
     ["To minimize cost", "To maximize efficiency", "To ensure safety", "To meet functional requirements"], "D"),
    ("Machine Design", "Which of the following is NOT considered a type of machine element?",
     ["Gear", "Shaft", "Bracket", "Bearing"], "C"),
    ("Machine Design", "Which gear is used to change the direction of rotation?",
     ["Spur gear", "Helical gear", "Bevel gear", "Rack and pinion"], "C"),
    ("Heat Transfer", "Which mode of heat transfer does not require a medium?",
     ["Conduction", "Radiation", "Convection", "None of the above"], "B"),
    ("Heat Transfer", "Which of the following is an example of conduction?",
     ["Heating a room using a heater", "Cooling of hot coffee through contact with a cooler surface",
      "Heat transfer in a fluid due to density differences", "Heat transfer through electromagnetic waves"], "B"),
    ("Heat Transfer", "Which property measures a material's ability to conduct heat?",
     ["Density", "Specific heat", "Temperature", "Thermal conductivity"], "D"),
    ("Manufacturing Processes", "Which process involves removing material from a workpiece?",
     ["Casting", "Forging", "Machining", "Welding"], "C"),
    ("Manufacturing Processes", "What is the primary purpose of a lathe?",
     ["Forming metal parts", "Joining metal parts", "Shaping metal parts", "Removing material from metal parts"], "D"),
    ("Manufacturing Processes",
     "Which process shapes materials by compressive forces applied through dies or hammers?",
     ["Milling", "Turning", "Forging", "Drilling"], "C"),
    ("Quality", "What is the primary goal of quality control in manufacturing?",
     ["Maximizing production speed", "Minimizing material cost",
      "Ensuring products meet specified standards", "Increasing equipment efficiency"], "C"),
    ("Quality", "Which of the following is NOT a phase of Six Sigma (DMAIC)?",
     ["Define", "Measure", "Analyze", "Standardize"], "D"),
    ("Quality", "Which statistical tool is commonly used to analyze variation in a process?",
     ["Histogram", "Scatter plot", "Box plot", "Control chart"], "D"),
]

ELECTRICAL = [
    ("Circuit Theory", "Which element cannot be analyzed using Ohm's law?",
     ["Capacitors", "Inductors", "Transistors", "Resistance"], "C"),
    ("AC Fundamentals", "Which statement about alternating current is incorrect?",
     ["Frequency is zero", "Magnitude changes with time",
      "Can be transmitted long distances with less power loss", "Flows in both directions"], "A"),
    ("Electrostatics", "What is the direction of electron drift velocity with respect to the electric field?",
     ["Same as the field", "Opposite to the field", "Perpendicular, positive direction",
      "Perpendicular, negative direction"], "B"),
    ("Circuit Theory", "Current density when 30 A passes through a 0.5 m² cross-section?",
     ["7.5 A/m²", "15 A/m²", "60 A/m²", "120 A/m²"], "C"),
    ("Circuit Theory", "R1 and R2 are in series and R1 > R2. Which is correct about power consumed?",
     ["R1 consumes more", "R2 consumes more", "Both consume the same", "Cannot be established"], "A"),
    ("Electrostatics", "What kind of quantity is electric potential?",
     ["Vector", "Tensor", "Scalar", "Dimensionless"], "C"),
    ("Transformers", "Primary turns in a 200/1000 V transformer if emf per turn is 10 V?",
     ["5", "10", "20", "40"], "C"),
    ("AC Fundamentals", "Correct representation of average value in an AC circuit?",
     ["RMS / Form factor", "RMS × Form factor", "RMS / Peak factor", "RMS × Peak factor"], "A"),
    ("Electrostatics", "How many electrons make up 2 coulombs?",
     ["6.24 × 10¹⁸", "12.48 × 10¹⁸", "1.602 × 10¹⁹", "3.204 × 10¹⁹"], "B"),
    ("Basics", "What is responsible for current flow?",
     ["Protons", "Electrons", "Nucleus", "Protons and electrons"], "B"),
    ("Basics", "On which factor does the resistivity of a material depend?",
     ["Temperature", "Area of cross-section", "Length", "All of the above"], "A"),
    ("Basics", "What is an electrical circuit?",
     ["Device that generates electricity", "Device that stores electricity",
      "Path along which current can flow", "Device that measures electricity"], "C"),
    ("Protection", "What is a circuit breaker?",
     ["Converts electrical to mechanical energy", "Stores electrical energy", "Measures electrical energy",
      "Interrupts current when it exceeds a safe level"], "D"),
    ("Transformers", "What is a transformer?",
     ["Converts AC to DC", "Stores electrical energy", "Regulates electrical energy",
      "Changes the voltage level of AC"], "D"),
    ("Machines", "Which motor is most common in industry?",
     ["DC motor", "AC induction motor", "Stepper motor", "Brushless DC motor"], "B"),
    ("Components", "Function of a capacitor in a circuit?",
     ["Store electrical energy", "Convert AC to DC", "Regulate voltage", "Control current flow"], "A"),
    ("Power Electronics", "Which circuit converts AC to DC?",
     ["Rectifier", "Amplifier", "Filter", "Oscillator"], "A"),
    ("Machines", "Which motor is commonly used in elevators and cranes?",
     ["DC motor", "AC induction motor", "Stepper motor", "Synchronous motor"], "A"),
    ("Basics", "Magnesium vapour in a lamp gives",
     ["Green light", "Yellow light", "Blue light", "Red light"], "A"),
    ("Basics", "Conductors A and B, same material, lengths l and 2l, radii r and 2r. Ratio of specific resistance?",
     ["1:3", "1:1", "1:4", "1:5"], "B"),
    ("Circuit Theory", "Which theorem applies to both linear and non-linear circuits?",
     ["Superposition", "Thevenin's", "None of the above", "Norton's"], "C"),
    ("Machines", "Which motor has insufficient starting torque, for the same HP rating and full-load speed?",
     ["Three-phase induction", "Shunt", "Synchronous", "Differential compound"], "C"),
    ("Power Electronics", "Primary function of a rectifier in power electronics?",
     ["Convert AC to DC", "Convert DC to AC", "Step up voltage", "Step down voltage"], "A"),
    ("Electrostatics", "What is constant for a charged spherical shell?",
     ["Potential outside", "Potential inside", "Field outside", "Field inside"], "B"),
    ("Electrostatics", "Where does electrostatic shielding occur in a charged spherical shell?",
     ["Where potential outside is zero", "Where potential inside is zero",
      "Field outside the shell is zero", "Field inside the shell is zero"], "D"),
    ("AC Fundamentals", "Correct representation of peak value in an AC circuit?",
     ["RMS / Peak factor", "RMS × Form factor", "RMS / Form factor", "RMS × Peak factor"], "D"),
    ("Machines", "Motor used in heavy construction equipment for high torque?",
     ["Synchronous", "Induction", "DC series", "Stepper"], "C"),
    ("Basics", "Relationship between V, I and R?",
     ["V = I/R", "V = I²R", "V = IR", "V = R/I"], "C"),
    ("Machines", "Which is a method of DC motor speed control?",
     ["Varying armature voltage", "Changing frequency", "Altering magnetic flux", "Both A and C"], "D"),
    ("Machines", "A 3-phase induction motor is mainly used for which load?",
     ["Variable speed, low torque", "Constant speed, high torque", "Variable speed, high torque",
      "High speed, low torque"], "B"),
    ("Machines", "Which braking recovers energy?",
     ["Plugging", "Regenerative", "Dynamic", "Eddy current"], "B"),
    ("Control Systems", "In a control system, feedback is used to",
     ["Increase input signal", "Reduce steady-state error", "Amplify noise", "None of the above"], "B"),
    ("Components", "Which component stores energy in an electric field?",
     ["Resistor", "Inductor", "Capacitor", "Diode"], "C"),
    ("Transformers", "Usual efficiency range of a transformer?",
     ["60-70%", "70-80%", "90-99%", "100%"], "C"),
    ("Machines", "Used for high-precision position control in robotics?",
     ["Stepper motor", "Induction motor", "DC shunt motor", "Synchronous motor"], "A"),
    ("Power Electronics", "Advantage of IGBT over MOSFET?",
     ["Lower switching speed", "Higher switching losses", "Higher power handling capacity", "Less efficient"], "C"),
    ("Construction Equipment", "Which component controls hydraulic pump speed in a construction vehicle?",
     ["Microcontroller", "Variable Frequency Drive", "PLC", "Servo motor"], "B"),
    ("Machines", "What happens when an induction motor rotor runs at synchronous speed?",
     ["Maximum torque is developed", "No torque is produced", "Maximum current is drawn", "The motor stalls"], "B"),
    ("AC Fundamentals", "Power factor of an AC system is a measure of",
     ["System efficiency", "Reactive power", "Ratio of real to apparent power", "Voltage regulation"], "C"),
    ("Construction Equipment", "Sensor commonly used to measure position in construction equipment?",
     ["LVDT", "Thermocouple", "Strain gauge", "Tachometer"], "A"),
    ("Power Electronics", "In which converter is output always greater than input?",
     ["Buck", "Boost", "Buck-boost", "Flyback"], "B"),
    ("AC Fundamentals", "True for a series RLC circuit at resonance?",
     ["Impedance is maximum", "Current is minimum", "Power factor is zero",
      "Voltage and current are in phase"], "D"),
    ("Control Systems", "Diagram most commonly used in control systems?",
     ["Block diagram", "Wiring diagram", "Flowchart", "P&ID"], "A"),
    ("Construction Equipment", "Main purpose of a flywheel in construction equipment?",
     ["Store energy", "Reduce vibration", "Maintain constant speed", "All of the above"], "D"),
    ("Control Systems", "Control strategy widely used for precise equipment movement?",
     ["Proportional", "PID", "ON-OFF", "Derivative"], "B"),
    ("Construction Equipment", "Most common battery for electric construction equipment?",
     ["Lead-acid", "Nickel-cadmium", "Lithium-ion", "Zinc-carbon"], "C"),
    ("Instrumentation", "Role of a transducer?",
     ["Store electrical energy", "Convert one form of energy into another", "Amplify signals",
      "Filter signals"], "B"),
    ("Automation", "Primary function of a PLC in industrial automation?",
     ["Control electric motors", "Monitor temperature", "Execute programmed logic",
      "Provide sensor feedback"], "C"),
    ("Machines", "Why is a motor first connected in star in a star-delta starter?",
     ["To reduce voltage", "To increase current", "To limit starting current", "To increase speed"], "C"),
    ("Protection", "Which device protects heavy equipment from short circuits?",
     ["Circuit breaker", "Contactor", "Transistor", "Transformer"], "A"),
]

ELECTRONICS = [
    ("Basic Electronics", "Which of the following is a passive component?",
     ["Transistor", "Resistor", "Op-amp", "SCR"], "B"),
    ("Basic Electronics", "What is the unit of capacitance?", ["Henry", "Ohm", "Farad", "Siemens"], "C"),
    ("Basic Electronics", "What is the typical forward voltage drop of a silicon diode?",
     ["0.7 V", "0.2 V", "1.5 V", "5 V"], "A"),
    ("Basic Electronics", "Which diode is commonly used for voltage regulation?",
     ["LED", "Photodiode", "Varactor diode", "Zener diode"], "D"),
    ("Analog Electronics", "What are the three terminals of a BJT?",
     ["Gate, Drain, Source", "Base, Collector, Emitter", "Anode, Cathode, Gate", "Input, Output, Ground"], "B"),
    ("Analog Electronics", "The input impedance of an ideal op-amp is",
     ["Zero", "100 ohms", "Infinite", "1 kilo-ohm"], "C"),
    ("Analog Electronics", "Which circuit removes ripple after rectification?",
     ["Filter", "Oscillator", "Clipper", "Multivibrator"], "A"),
    ("Digital Electronics", "Which of the following is a universal gate?", ["AND", "OR", "XOR", "NAND"], "D"),
    ("Digital Electronics", "What is the binary equivalent of decimal 10?",
     ["1001", "1010", "1100", "0110"], "B"),
    ("Digital Electronics", "Which device stores one bit of data?",
     ["Multiplexer", "Decoder", "Flip-flop", "Adder"], "C"),
    ("Microcontrollers and Embedded Systems", "What mainly distinguishes a microcontroller from a microprocessor?",
     ["Memory and I/O are built into the chip", "It has no CPU", "It cannot be programmed",
      "It works only on AC"], "A"),
    ("Microcontrollers and Embedded Systems", "What does an ADC do?",
     ["Converts digital to analog", "Amplifies current", "Stores programs", "Converts analog to digital"], "D"),
    ("Microcontrollers and Embedded Systems",
     "Which technique is commonly used to control a proportional solenoid valve from a controller?",
     ["Amplitude modulation", "Pulse Width Modulation (PWM)", "Frequency multiplexing", "Rectification"], "B"),
    ("Microcontrollers and Embedded Systems", "Which memory retains data when power is off?",
     ["RAM", "Cache", "Flash", "CPU register"], "C"),
    ("Sensors and Instrumentation", "Which sensor is commonly used to measure engine coolant temperature?",
     ["NTC thermistor", "LVDT", "Strain gauge", "Proximity sensor"], "A"),
    ("Sensors and Instrumentation", "Which sensor is commonly used to measure engine speed?",
     ["Thermocouple", "Load cell", "Float sensor", "Hall effect sensor"], "D"),
    ("Sensors and Instrumentation", "Which signal range is a common industrial standard for sensor transmission?",
     ["0-1 A", "4-20 mA", "230 V AC", "1-2 µA"], "B"),
    ("Vehicle Communication and Telematics",
     "Which protocol is most widely used for communication between ECUs in construction equipment?",
     ["HDMI", "VGA", "CAN bus", "SATA"], "C"),
    ("Vehicle Communication and Telematics", "What is the purpose of the 120 ohm resistors at the ends of a CAN bus?",
     ["Prevent signal reflections", "Increase supply voltage", "Store data", "Charge the battery"], "A"),
    ("Vehicle Communication and Telematics", "Geo-fencing in a machine telematics system is used to",
     ["Cool the engine", "Increase hydraulic pressure", "Charge the battery",
      "Alert when a machine crosses a set boundary"], "D"),
    ("Vehicle Communication and Telematics", "Which technology gives the location of a machine?",
     ["RFID only", "GPS", "Infrared", "HDMI"], "B"),
    ("Power Electronics and Vehicle Electronics", "Which device protects a circuit from reverse battery polarity?",
     ["Capacitor", "Inductor", "Series diode", "Potentiometer"], "C"),
    ("Power Electronics and Vehicle Electronics", "Why is a flyback diode connected across a relay coil?",
     ["To suppress the voltage spike at switch-off", "To increase coil current",
      "To rectify the mains supply", "To reduce coil resistance"], "A"),
    ("Power Electronics and Vehicle Electronics", "What is the function of an ECU in an engine?",
     ["Store fuel", "Lubricate parts", "Generate hydraulic power",
      "Control engine functions using sensor inputs"], "D"),
    ("Power Electronics and Vehicle Electronics", "Which instrument is used to view a signal waveform?",
     ["Multimeter", "Oscilloscope", "Megger", "Tachometer"], "B"),
]

GK = [
    ("Who developed the first programmable computer?",
     ["Charles Babbage", "Tommy Flowers", "Steve Jobs", "Bill Gates"], "B"),
    ("What type of steel has carbon as its principal hardening agent?",
     ["Stainless Steel", "High Speed Steel", "Carbon steel", "Mild Steel"], "C"),
    ("A capacitor stores energy. Is the energy stored as?",
     ["Magnetic field", "Static Field", "Electric field", "All of the above"], "C"),
    ("Which Auto brands also produce construction equipment vehicles?",
     ["VW", "Hyundai", "Toyota", "BMW"], "B"),
    ("What is the smallest car model ever made?",
     ["Peel P50", "VW Beetle", "Tata Nano", "Daewoo Matiz"], "A"),
    ("Who is known for inventing the gas-powered internal combustion engine?",
     ["Rudolf Diesel", "Giovanni Agnelli", "Karl Benz", "Nicolaus Otto"], "D"),
    ("What is a large molecule with two alternating mers known as?",
     ["Cross-linked Polymer", "Natural Polymer", "Copolymer", "Linear Polymer"], "C"),
    ("Which device measures the velocity of a bullet?",
     ["Chronograph", "Radar Gun", "Laser Speed Gun", "Anemometer"], "A"),
    ("What is the mixing of gases due to molecular motion called?",
     ["Emulsion", "Diffusion", "Dilation", "Osmosis"], "B"),
    ("What is a concurrent force system?",
     ["Forces converge opposite to each other", "Forces converge perpendicular to each other",
      "Forces converge at a single point", "Forces converge at equal distance"], "C"),
    ("What is the force of attraction on a body called?",
     ["Electrostatic", "Gravity", "Magnetic", "Van der Waals force"], "B"),
    ("What do we call fluids at rest?",
     ["Static Fluids", "Still fluids", "Stable Fluids", "Stable fluids"], "A"),
    ("What is the most abundant metal in nature?",
     ["Iron", "Copper", "Mercury", "Aluminium"], "D"),
    ("What does ABS stand for in automotive technology?",
     ["Accelerator Brake Clutch", "Advanced Brake System", "Anti-lock Braking System",
      "Advanced BUS System"], "C"),
    ("Which company produces the Mustang sports car?",
     ["Mercedes Benz", "Chrysler", "VW", "Ford"], "D"),
    ("Who invented the first automobile?",
     ["Karl Benz", "Enzo Ferrari", "Ferruccio Lamborghini", "Ettore Bugatti"], "A"),
    ("What is the top speed of the Bugatti Chiron?",
     ["318 km/h", "320 km/h", "420 km/h", "518 km/h"], "C"),
    ("Which Japanese automaker produces the Prius hybrid vehicle?",
     ["Toyota", "Honda", "Nissan", "Mazda"], "A"),
    ("What does an SUV stand for?",
     ["Support Utility Vehicle", "Spare Utility Vehicle", "Standard Utility Vehicle", "Sport Utility Vehicle"], "D"),
    ("What is the purpose of a spoiler on a car?",
     ["Improve Style", "Improve aerodynamics", "Improve mileage", "All these"], "B"),
    ("What is the purpose of an alternator in a vehicle's electrical system?",
     ["To generate electrical power", "To generate compressed air", "To circulate Coolant",
      "To treat the exhaust gas"], "A"),
    ("What does CVT stand for in automotive terminology?",
     ["Common Valve Train", "Continuously Variable Turbo", "Continuously Variable Transmission",
      "Common Valve Turbo"], "C"),
    ("Which automotive technology assists drivers in maintaining a safe distance from the vehicle ahead "
     "by automatically adjusting speed?", ["ACC", "ABS", "FCW", "RWD"], "A"),
    ("Which German automaker produces the 911 sports car?",
     ["VW", "BMW", "Mercedes-Benz", "Porsche"], "D"),
    ("What is the purpose of a turbocharger in an engine?",
     ["Increase engine power", "Compressing air", "Booster", "Fuel injection"], "A"),
]

# Mindset quiz: statement, direction. fixed = points 0,1,2,3 ; growth = 3,2,1,0
# (columns: Strongly Agree, Agree, Disagree, Strongly Disagree). Maximum 20 x 3 = 60.
MINDSET_OPTIONS = ["Strongly Agree", "Agree", "Disagree", "Strongly Disagree"]
MINDSET = [
    ("Your intelligence is something very basic about you that you can't change very much.", "fixed", "ability"),
    ("No matter how much intelligence you have, you can always change it quite a bit.", "growth", "ability"),
    ("You can always substantially change how intelligent you are.", "growth", "ability"),
    ("You are a certain kind of person, and there is not much that can be done to really change that.",
     "fixed", "personality"),
    ("You can always change basic things about the kind of person you are.", "growth", "personality"),
    ("Music talent can be learned by anyone", "growth", "ability"),
    ("Only a few people will be truly good at sports – you have to be “born with it.”", "fixed", "ability"),
    ("Math is much easier to learn if you are male or maybe come from a culture who values math.",
     "fixed", "ability"),
    ("The harder you work at something, the better you will be at it.", "growth", "ability"),
    ("No matter what kind of person you are, you can always change substantially.", "growth", "personality"),
    ("Trying new things is stressful for me and I avoid it.", "fixed", "ability"),
    ("Some people are good and kind, and some are not – it's not often that people change.",
     "fixed", "personality"),
    ("I appreciate when people, parents, coaches, teachers give me feedback about my performance.",
     "growth", "ability"),
    ("I often get angry when I get feedback about my performance.", "fixed", "ability"),
    ("All human beings without a brain injury or birth defect are capable of the same amount of learning.",
     "growth", "ability"),
    ("You can learn new things, but you can't really change how intelligent you are.", "fixed", "ability"),
    ("You can do things differently, but the important parts of who you are can't really be changed.",
     "fixed", "personality"),
    ("Human beings are basically good, but sometimes make terrible decisions.", "growth", "personality"),
    ("An important reason why I do my school work is that I like to learn new things.", "growth", "ability"),
    ("Truly smart people do not need to try hard.", "fixed", "ability"),
]
# (minimum points, label), highest first. Source: Bull_Mindset_Quiz_Answer_Key.
MINDSET_BANDS = [(45, "Strong Growth Mindset"), (34, "Growth Mindset with some Fixed ideas"),
                 (21, "Fixed Mindset with some Growth ideas"), (0, "Strong Fixed Mindset")]

# PLACEHOLDER aptitude questions (no source paper supplied): replace via admin upload.
APTITUDE_SAMPLE = [
    ("Percentages", "single", "What is 20% of 150?", ["25", "30", "35", "40"], "B"),
    ("Mensuration", "numeric", "Area of a circle of radius 7 cm, in cm² (use pi = 22/7)?", [], "154|0.5"),
    ("Series", "single", "Next number in the series 2, 6, 12, 20, 30, ?", ["40", "42", "44", "36"], "B"),
    ("Coding", "single", "If CAT is coded as DBU, how is DOG coded?", ["EPH", "EPG", "DPH", "FQI"], "A"),
    ("Time and work", "numeric",
     "A can finish a job in 10 days and B in 15 days. Working together, in how many days?", [], "6"),
]

# Options that refer to other options or to the whole list must keep their order.
_ORDER_BOUND = re.compile(r"(all|none) of the (above|these)|all these|both [a-d] and|cannot be established", re.I)


def _opts(texts):
    return [{"t": t, "img": ""} for t in texts]


def _q(qid, section, topic, qtype, text, options, answer, shuffle, by):
    return {"qid": qid, "section": section, "topic": topic, "difficulty": "", "role": "All", "qtype": qtype,
            "question": text, "image": "", "options": _opts(options), "answer": answer, "marks": None,
            "shuffle_opts": shuffle, "active": True, "updated_by": by,
            "updatedAt": datetime.now(timezone.utc).isoformat()}


def _mcq(prefix, section, rows, by="HR master (PDF)"):
    out = []
    for i, (topic, text, options, key) in enumerate(rows, 1):
        shuffle = not any(_ORDER_BOUND.search(o) for o in options)
        out.append(_q(f"{prefix}{i:03d}", section, topic, "single", text, options, key, shuffle, by))
    return out


def build_bank(include_samples=True):
    """All questions as documents ready for db.put_question().
    include_samples adds the PLACEHOLDER aptitude questions (no real Aptitude paper was supplied)."""
    bank = []
    if include_samples:
        bank += [_q(f"APT{i:03d}", SEC_APT, topic, qt, text, opts, key, qt == "single", "sample")
                 for i, (topic, qt, text, opts, key) in enumerate(APTITUDE_SAMPLE, 1)]
    for i, (text, direction, topic) in enumerate(MINDSET, 1):
        pts = "0,1,2,3" if direction == "fixed" else "3,2,1,0"
        bank.append(_q(f"MIND{i:03d}", SEC_MIND, f"{topic} - {direction}", "scale", text,
                       MINDSET_OPTIONS, pts, False, "HR master (PDF)"))
    bank += _mcq("GK", SEC_GK, [(None, t, o, k) for t, o, k in GK])
    bank += _mcq("MECH", SEC_MECH, MECHANICAL)
    bank += _mcq("ELEC", SEC_ELEC, ELECTRICAL)
    bank += _mcq("ELN", SEC_ELN, ELECTRONICS)
    for q in bank:
        q["topic"] = q["topic"] or "General Knowledge"
    return bank


def load_bank(db, include_samples=True, replace_samples=False):
    """Insert missing questions. With replace_samples, deactivate old generic sample questions (Q001..)."""
    have = {q["qid"]: q for q in db.questions()}
    added = 0
    for q in build_bank(include_samples):
        if q["qid"] not in have:
            db.put_question(q)
            added += 1
    if replace_samples:
        for qid, q in have.items():
            if q.get("updated_by") == "sample" and not qid.startswith("APT") and q.get("active"):
                q["active"] = False
                db.put_question(q)
    return added
