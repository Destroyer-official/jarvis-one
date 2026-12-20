export type AGIPaper = {
  id: string;
  title: string;
  year: number;
  authors: string[];
  abstract: string;
  logicChecklist: {
    testTimeDeliberation: boolean;
    mathProofGeneration: boolean;
    algorithmicStability: boolean;
    multiAgentCoordination: boolean;
    formalVerification: boolean;
  };
  metrics: {
    citations: number;
    deliberationDepth: number;
  }
};

import realData from './data.json';

export const CATALOG: AGIPaper[] = realData as AGIPaper[];
