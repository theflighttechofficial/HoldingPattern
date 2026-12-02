// Reference tables: airline ICAO codes and aircraft type designators, for labels and search.
// Airline names follow the ICAO three-letter designator in the callsign; types follow ICAO Doc 8643 designators.

export const AIRLINES = {
  IGO: ['IndiGo', '6E'], AIC: ['Air India', 'AI'], AXB: ['Air India Express', 'IX'], AKJ: ['Akasa Air', 'QP'],
  SEJ: ['SpiceJet', 'SG'], LLR: ['Alliance Air', '9I'], VTI: ['Vistara', 'UK'], IAD: ['AirAsia India', 'I5'],
  SDG: ['Star Air', 'S5'], BDA: ['Blue Dart', 'BZ'],
  UAE: ['Emirates', 'EK'], QTR: ['Qatar Airways', 'QR'], ETD: ['Etihad', 'EY'], FDB: ['flydubai', 'FZ'],
  ABY: ['Air Arabia', 'G9'], OMA: ['Oman Air', 'WY'], GFA: ['Gulf Air', 'GF'], KAC: ['Kuwait Airways', 'KU'],
  SVA: ['Saudia', 'SV'], JZR: ['Jazeera Airways', 'J9'], SIA: ['Singapore Airlines', 'SQ'], TGW: ['Scoot', 'TR'],
  MAS: ['Malaysia Airlines', 'MH'], AXM: ['AirAsia', 'AK'], MXD: ['Batik Air Malaysia', 'OD'], BTK: ['Batik Air', 'ID'],
  THA: ['Thai Airways', 'TG'], AIQ: ['Thai AirAsia', 'FD'], ALK: ['SriLankan', 'UL'], BBC: ['Biman Bangladesh', 'BG'],
  UBG: ['US-Bangla', 'BS'], RNA: ['Nepal Airlines', 'RA'], DRK: ['Druk Air', 'KB'], CPA: ['Cathay Pacific', 'CX'],
  CSN: ['China Southern', 'CZ'], CES: ['China Eastern', 'MU'], CCA: ['Air China', 'CA'], CSC: ['Sichuan Airlines', '3U'],
  KAL: ['Korean Air', 'KE'], JAL: ['Japan Airlines', 'JL'], ANA: ['All Nippon Airways', 'NH'], VJC: ['VietJet', 'VJ'],
  HVN: ['Vietnam Airlines', 'VN'], RBA: ['Royal Brunei', 'BI'], GIA: ['Garuda Indonesia', 'GA'], QFA: ['Qantas', 'QF'],
  BAW: ['British Airways', 'BA'], VIR: ['Virgin Atlantic', 'VS'], DLH: ['Lufthansa', 'LH'], AFR: ['Air France', 'AF'],
  KLM: ['KLM', 'KL'], SWR: ['Swiss', 'LX'], AUA: ['Austrian', 'OS'], FIN: ['Finnair', 'AY'], THY: ['Turkish Airlines', 'TK'],
  AFL: ['Aeroflot', 'SU'], UAL: ['United', 'UA'], AAL: ['American', 'AA'], ACA: ['Air Canada', 'AC'],
  ETH: ['Ethiopian', 'ET'], KQA: ['Kenya Airways', 'KQ'], MSR: ['EgyptAir', 'MS'], RJA: ['Royal Jordanian', 'RJ'],
  ELY: ['El Al', 'LY'], IRA: ['Iran Air', 'IR'], PIA: ['Pakistan International', 'PK'], KZR: ['Air Astana', 'KC'],
  UZB: ['Uzbekistan Airways', 'HY'], AZG: ['Silk Way West', '7L'], FDX: ['FedEx', 'FX'], UPS: ['UPS', '5X'],
  GTI: ['Atlas Air', '5Y'], CLX: ['Cargolux', 'CV'], DHK: ['DHL Air UK', 'D0'], BCS: ['DHL (EAT Leipzig)', 'QY'],
  VJT: ['VistaJet', ''], ICV: ['Cargolux Italia', 'C8'], SXS: ['SunExpress', 'XQ'],
};

export const TYPES = {
  A19N: 'Airbus A319neo', A20N: 'Airbus A320neo', A21N: 'Airbus A321neo', A318: 'Airbus A318', A319: 'Airbus A319',
  A320: 'Airbus A320', A321: 'Airbus A321', A306: 'Airbus A300-600', A310: 'Airbus A310', A332: 'Airbus A330-200',
  A333: 'Airbus A330-300', A338: 'Airbus A330-800neo', A339: 'Airbus A330-900neo', A343: 'Airbus A340-300',
  A346: 'Airbus A340-600', A359: 'Airbus A350-900', A35K: 'Airbus A350-1000', A388: 'Airbus A380', BCS1: 'Airbus A220-100',
  BCS3: 'Airbus A220-300', B712: 'Boeing 717', B733: 'Boeing 737-300', B734: 'Boeing 737-400', B737: 'Boeing 737-700',
  B738: 'Boeing 737-800', B739: 'Boeing 737-900', B37M: 'Boeing 737 MAX 7', B38M: 'Boeing 737 MAX 8',
  B39M: 'Boeing 737 MAX 9', B3XM: 'Boeing 737 MAX 10', B744: 'Boeing 747-400', B748: 'Boeing 747-8', B752: 'Boeing 757-200',
  B753: 'Boeing 757-300', B762: 'Boeing 767-200', B763: 'Boeing 767-300', B764: 'Boeing 767-400', B772: 'Boeing 777-200',
  B77L: 'Boeing 777-200LR/F', B773: 'Boeing 777-300', B77W: 'Boeing 777-300ER', B778: 'Boeing 777-8', B779: 'Boeing 777-9',
  B788: 'Boeing 787-8', B789: 'Boeing 787-9', B78X: 'Boeing 787-10', MD11: 'McDonnell Douglas MD-11',
  AT43: 'ATR 42-300', AT45: 'ATR 42-500', AT46: 'ATR 42-600', AT72: 'ATR 72', AT75: 'ATR 72-500', AT76: 'ATR 72-600',
  DH8A: 'Dash 8-100', DH8C: 'Dash 8-300', DH8D: 'De Havilland Dash 8-400', E170: 'Embraer 170', E175: 'Embraer 175',
  E190: 'Embraer 190', E195: 'Embraer 195', E290: 'Embraer E190-E2', E295: 'Embraer E195-E2', E145: 'Embraer ERJ-145',
  CRJ2: 'Bombardier CRJ200', CRJ7: 'Bombardier CRJ700', CRJ9: 'Bombardier CRJ900', DHC6: 'DHC-6 Twin Otter',
  D228: 'Dornier 228', C208: 'Cessna 208 Caravan', SU95: 'Sukhoi Superjet 100', C919: 'COMAC C919', ARJ21: 'COMAC ARJ21',
  IL76: 'Ilyushin Il-76', A124: 'Antonov An-124', A400: 'Airbus A400M', GLEX: 'Bombardier Global Express',
  GL7T: 'Bombardier Global 7500', F900: 'Dassault Falcon 900', FA7X: 'Dassault Falcon 7X', CL60: 'Bombardier Challenger 600',
  GLF5: 'Gulfstream G550', GLF6: 'Gulfstream G650', LJ45: 'Learjet 45', PC12: 'Pilatus PC-12', B190: 'Beechcraft 1900',
};

/** Airline name for a callsign such as "IGO2002", or null. */
export function airlineOf(callsign) {
  if (!callsign || callsign.length < 3) return null;
  const a = AIRLINES[callsign.slice(0, 3)];
  return a ? a[0] : null;
}

/** Flight number the way passengers see it ("IGO2002" -> "6E 2002"), or null. */
export function flightNo(callsign) {
  if (!callsign || callsign.length < 4) return null;
  const a = AIRLINES[callsign.slice(0, 3)];
  return a && a[1] ? `${a[1]} ${callsign.slice(3)}` : null;
}

export const typeName = t => (t ? TYPES[t] || t : null);

/** Short family label for grouping ("A20N" -> "A320neo"). */
export function typeShort(t) {
  if (!t) return 'Unknown';
  const n = TYPES[t];
  return n ? n.replace(/^(Airbus|Boeing|Embraer|Bombardier|De Havilland|McDonnell Douglas|COMAC|Dassault|Gulfstream|Beechcraft|Cessna|Pilatus|Ilyushin|Antonov|Sukhoi|Learjet) /, '') : t;
}
